from __future__ import annotations

import copy
import inspect
import json
import logging
import re
from typing import Any, TypeVar

from langchain_core.messages import BaseMessage, SystemMessage
from langchain_core.prompts import ChatPromptTemplate
from pydantic import BaseModel, ValidationError

from app.config import settings
from app.core.security import redact_secrets
from app.schemas.agent import GeneratedTest, TestGenerationResult
from app.services.llm.exceptions import (
    LLMEmptyResponseError,
    LLMInvalidJSONError,
    LLMParsingError,
    LLMRefusalError,
    LLMTruncatedResponseError,
)

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

_CODE_FENCE_RE = re.compile(
    r"^\s*```(?:json)?\s*\n?(.*?)\n?\s*```\s*$",
    re.DOTALL | re.IGNORECASE,
)

_REFUSAL_MARKERS = (
    "i cannot fulfill",
    "i can't fulfill",
    "i cannot assist with",
    "i'm sorry, i cannot",
    "i am sorry, i cannot",
    "as an ai, i cannot",
    "i must refuse",
)

_UNSUPPORTED_STRICT_SCHEMA_KEYWORDS: frozenset[str] = frozenset({
    "default",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "multipleOf",
    "minLength",
    "maxLength",
    "pattern",
    "format",
    "minItems",
    "maxItems",
    "uniqueItems",
    "title",
})


def truncate_for_log(value: Any, max_chars: int | None = None) -> str:
    """Safely format and truncate potentially large LLM payloads for logging."""
    limit = max_chars if max_chars is not None else settings.LLM_LOG_RAW_PREVIEW_CHARS
    if value is None:
        return "<None>"
    text = str(value).replace("\r", "\\r").replace("\n", "\\n")
    if len(text) <= limit:
        return text
    return f"{text[:limit]}... [truncated, total_chars={len(text)}]"


def _resolve_schema_refs(
    node: Any,
    defs: dict[str, Any],
    seen: frozenset[str] = frozenset(),
) -> Any:
    if isinstance(node, list):
        return [_resolve_schema_refs(item, defs, seen) for item in node]
    if not isinstance(node, dict):
        return node

    if "$ref" in node:
        ref = str(node["$ref"])
        ref_name = ref.rsplit("/", 1)[-1]
        if ref_name in seen:
            raise ValueError(f"Recursive JSON schema reference is unsupported in strict mode: {ref}")
        if ref_name not in defs:
            raise ValueError(f"Unresolved JSON schema reference: {ref}")
        target = _resolve_schema_refs(defs[ref_name], defs, seen | {ref_name})
        siblings = {
            k: _resolve_schema_refs(v, defs, seen)
            for k, v in node.items()
            if k != "$ref"
        }
        if isinstance(target, dict):
            return {**target, **siblings}
        return target

    return {
        k: _resolve_schema_refs(v, defs, seen)
        for k, v in node.items()
        if k != "$defs"
    }


def _simplify_strict_schema_node(
    node: Any,
    *,
    is_root: bool = False,
    root_title: str = "",
) -> Any:
    if isinstance(node, list):
        return [_simplify_strict_schema_node(item) for item in node]
    if not isinstance(node, dict):
        return node

    out: dict[str, Any] = {}

    if "anyOf" in node and isinstance(node["anyOf"], list):
        simplified_variants = [
            _simplify_strict_schema_node(variant) for variant in node["anyOf"]
        ]
        non_null = [v for v in simplified_variants if v != {"type": "null"}]
        has_null = any(v == {"type": "null"} for v in simplified_variants)
        if (
            has_null
            and len(non_null) == 1
            and isinstance(non_null[0], dict)
            and isinstance(non_null[0].get("type"), str)
            and set(non_null[0].keys()) <= {"type", "enum"}
        ):
            out["type"] = [non_null[0]["type"], "null"]
            if "enum" in non_null[0]:
                out["enum"] = non_null[0]["enum"]
            if node.get("description"):
                out["description"] = node["description"]
            return out
        out["anyOf"] = simplified_variants

    for key, value in node.items():
        if key == "anyOf":
            continue
        if key in _UNSUPPORTED_STRICT_SCHEMA_KEYWORDS:
            continue
        if key == "description" and not value:
            continue
        if key == "properties":
            if not isinstance(value, dict):
                raise ValueError("JSON Schema 'properties' must be an object mapping")
            out["properties"] = {
                prop_name: _simplify_strict_schema_node(prop_schema)
                for prop_name, prop_schema in value.items()
            }
            continue
        out[key] = _simplify_strict_schema_node(value)

    if out.get("type") == "object" or "properties" in out:
        props = out.get("properties")
        if not isinstance(props, dict) or not props:
            raise ValueError(
                "Strict JSON Schema requires every object to define non-empty 'properties'"
            )
        out["type"] = "object"
        out["properties"] = props
        out["required"] = list(props.keys())
        out["additionalProperties"] = False

    if is_root and root_title:
        out["title"] = root_title

    return out


def validate_strict_json_schema(schema_node: dict[str, Any], *, path: str = "$") -> None:
    """Validate that a JSON Schema satisfies Groq strict structured output constraints."""
    if not isinstance(schema_node, dict):
        raise TypeError(f"Schema node at {path} must be an object")

    for forbidden in _UNSUPPORTED_STRICT_SCHEMA_KEYWORDS - {"title"}:
        if forbidden in schema_node:
            raise ValueError(
                f"Unsupported strict JSON Schema keyword '{forbidden}' at {path}"
            )

    if schema_node.get("type") == "object" or "properties" in schema_node:
        props = schema_node.get("properties")
        if not isinstance(props, dict) or not props:
            raise ValueError(f"Object at {path} must define non-empty 'properties'")
        if schema_node.get("additionalProperties") is not False:
            raise ValueError(f"Object at {path} must set additionalProperties=false")
        required = schema_node.get("required")
        if not isinstance(required, list) or set(required) != set(props.keys()):
            raise ValueError(f"Object at {path} must list all properties in 'required'")
        for prop_name, prop_schema in props.items():
            validate_strict_json_schema(prop_schema, path=f"{path}.{prop_name}")

    if "items" in schema_node:
        items = schema_node["items"]
        if not isinstance(items, dict):
            raise ValueError(f"Array items at {path} must be a schema object")
        validate_strict_json_schema(items, path=f"{path}[]")

    if "anyOf" in schema_node:
        for idx, variant in enumerate(schema_node["anyOf"]):
            validate_strict_json_schema(variant, path=f"{path}.anyOf[{idx}]")


def build_strict_json_schema(schema: type[BaseModel] | dict[str, Any]) -> dict[str, Any]:
    """Build and validate a simplified Groq-compatible strict JSON Schema."""
    if isinstance(schema, dict):
        raw_schema = copy.deepcopy(schema)
        root_title = str(raw_schema.get("title") or "ResponseSchema")
    else:
        raw_schema = schema.model_json_schema()
        root_title = schema.__name__

    defs = raw_schema.get("$defs", {})
    if not isinstance(defs, dict):
        raise TypeError("Invalid $defs section in JSON Schema")

    resolved = _resolve_schema_refs(raw_schema, defs)
    simplified = _simplify_strict_schema_node(
        resolved,
        is_root=True,
        root_title=root_title,
    )
    validate_strict_json_schema(simplified)
    return simplified


def supports_param(fn: Any, param_name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    return param_name in sig.parameters or any(
        param.kind == inspect.Parameter.VAR_KEYWORD
        for param in sig.parameters.values()
    )


def extract_message_text(raw_output: Any) -> str:
    if raw_output is None:
        return ""
    if isinstance(raw_output, BaseMessage) or hasattr(raw_output, "content"):
        content = getattr(raw_output, "content", "")
        if isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, dict) and "text" in block:
                    parts.append(str(block["text"]))
                else:
                    parts.append(str(block))
            return "".join(parts)
        return str(content or "")
    if isinstance(raw_output, str):
        return raw_output
    return str(raw_output)


def extract_token_usage(raw_output: Any) -> dict[str, int] | None:
    """Extract input/output/total token usage from an AIMessage or metadata dict."""
    if raw_output is None:
        return None
    usage = getattr(raw_output, "usage_metadata", None)
    if isinstance(usage, dict) and usage:
        in_tok = int(usage.get("input_tokens") or 0)
        out_tok = int(usage.get("output_tokens") or 0)
        tot_tok = int(usage.get("total_tokens") or (in_tok + out_tok))
        return {
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "total_tokens": tot_tok,
        }
    response_meta = getattr(raw_output, "response_metadata", None)
    if isinstance(response_meta, dict):
        token_usage = response_meta.get("token_usage")
        if isinstance(token_usage, dict):
            in_tok = int(token_usage.get("prompt_tokens") or 0)
            out_tok = int(token_usage.get("completion_tokens") or 0)
            tot_tok = int(token_usage.get("total_tokens") or (in_tok + out_tok))
            return {
                "input_tokens": in_tok,
                "output_tokens": out_tok,
                "total_tokens": tot_tok,
            }
    return None


def extract_finish_reason(raw_output: Any) -> str | None:
    if raw_output is None:
        return None
    response_meta = getattr(raw_output, "response_metadata", None)
    if isinstance(response_meta, dict):
        fr = response_meta.get("finish_reason")
        if fr is not None:
            return str(fr)
    additional = getattr(raw_output, "additional_kwargs", None)
    if isinstance(additional, dict) and additional.get("finish_reason") is not None:
        return str(additional["finish_reason"])
    return None


def extract_reasoning_text(raw_output: Any) -> str | None:
    if raw_output is None:
        return None
    additional = getattr(raw_output, "additional_kwargs", None)
    if isinstance(additional, dict):
        reasoning = additional.get("reasoning_content") or additional.get("reasoning")
        if reasoning:
            return str(reasoning)
    direct = getattr(raw_output, "reasoning", None)
    if direct:
        return str(direct)
    return None


def extract_refusal_text(raw_output: Any) -> str | None:
    if raw_output is None:
        return None
    additional = getattr(raw_output, "additional_kwargs", None)
    if isinstance(additional, dict) and additional.get("refusal"):
        return str(additional["refusal"])
    response_meta = getattr(raw_output, "response_metadata", None)
    if isinstance(response_meta, dict) and response_meta.get("refusal"):
        return str(response_meta["refusal"])
    return None


def looks_like_refusal_text(text: str) -> bool:
    lowered = text.strip().lower()
    return any(marker in lowered for marker in _REFUSAL_MARKERS)


def strip_code_fences(text: str) -> str:
    stripped = text.strip()
    match = _CODE_FENCE_RE.match(stripped)
    if match:
        return match.group(1).strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if len(lines) >= 2 and lines[-1].strip() == "```":
            return "\n".join(lines[1:-1]).strip()
    return stripped


def extract_balanced_json_fragment(text: str) -> str | None:
    """Find the outermost balanced JSON object or array starting at the first brace."""
    start_idx = next((i for i, ch in enumerate(text) if ch in "{["), None)
    if start_idx is None:
        return None

    opener = text[start_idx]
    stack = ["]" if opener == "[" else "}"]
    in_string = False
    escaped = False
    for idx in range(start_idx + 1, len(text)):
        curr = text[idx]
        if in_string:
            if escaped:
                escaped = False
            elif curr == "\\":
                escaped = True
            elif curr == '"':
                in_string = False
            continue
        if curr == '"':
            in_string = True
        elif curr == "{":
            stack.append("}")
        elif curr == "[":
            stack.append("]")
        elif curr in "}]":
            if not stack or curr != stack[-1]:
                return None
            stack.pop()
            if not stack:
                return text[start_idx : idx + 1]
    return None


def repair_json_string(text: str) -> str:
    """Repair common LLM JSON mistakes (trailing commas, raw control chars in strings)."""
    out: list[str] = []
    in_string = False
    escaped = False
    i = 0
    length = len(text)

    while i < length:
        ch = text[i]
        if in_string:
            if escaped:
                if ch == "'":
                    out.pop()
                    out.append("'")
                else:
                    out.append(ch)
                escaped = False
            elif ch == "\\":
                out.append(ch)
                escaped = True
            elif ch == '"':
                out.append(ch)
                in_string = False
            elif ch == "\n":
                out.append("\\n")
            elif ch == "\r":
                out.append("\\r")
            elif ch == "\t":
                out.append("\\t")
            else:
                out.append(ch)
            i += 1
            continue

        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
            continue

        if ch == ",":
            j = i + 1
            while j < length and text[j] in " \t\r\n":
                j += 1
            if j < length and text[j] in "}]":
                i += 1
                continue

        out.append(ch)
        i += 1

    return "".join(out)


def recover_partial_objects_for_key(text: str, array_key: str) -> list[dict[str, Any]]:
    """Recover complete JSON objects from a truncated JSON array field."""
    key_match = re.search(rf'"{re.escape(array_key)}"\s*:\s*\[', text)
    if not key_match:
        return []
    marker_idx = key_match.end() - 1
    return _recover_objects_from_bracket(text, marker_idx)


def recover_partial_test_objects(text: str) -> list[dict[str, Any]]:
    """Recover complete JSON objects from a truncated generated_tests payload."""
    marker_idx = text.find("[")
    if marker_idx == -1:
        return []
    return _recover_objects_from_bracket(text, marker_idx)


def _recover_objects_from_bracket(text: str, marker_idx: int) -> list[dict[str, Any]]:

    recovered: list[dict[str, Any]] = []
    idx = marker_idx + 1
    length = len(text)

    while idx < length:
        while idx < length and text[idx] in " \t\r\n,":
            idx += 1
        if idx >= length or text[idx] == "]":
            break
        if text[idx] != "{":
            idx += 1
            continue

        fragment = extract_balanced_json_fragment(text[idx:])
        if not fragment:
            break
        try:
            obj = json.loads(repair_json_string(fragment))
            if isinstance(obj, dict):
                recovered.append(obj)
        except json.JSONDecodeError:
            pass
        idx += len(fragment)

    return recovered


def validate_test_generation_payload(
    payload: Any,
) -> tuple[TestGenerationResult, list[str]]:
    """Validate TestGenerationResult strictly while preserving valid items on partial failure."""
    if isinstance(payload, list):
        payload = {"generated_tests": payload}

    if not isinstance(payload, dict) or "generated_tests" not in payload:
        raise LLMParsingError("JSON payload missing required 'generated_tests' list")

    raw_items = payload.get("generated_tests")
    if not isinstance(raw_items, list):
        raise LLMParsingError("'generated_tests' must be a list")

    extra_keys = set(payload.keys()) - {"generated_tests"}
    if extra_keys:
        raise LLMParsingError(f"Unexpected top-level keys in response: {sorted(extra_keys)}")

    valid_tests: list[GeneratedTest] = []
    item_errors: list[str] = []

    for idx, item in enumerate(raw_items):
        try:
            valid_tests.append(GeneratedTest.model_validate(item))
        except ValidationError as exc:
            err_msg = f"Invalid generated test item #{idx + 1}: {exc.errors()[0]['msg']}"
            item_errors.append(err_msg)
            logger.warning(
                "Generated test item #%d failed validation: %s | item=%s",
                idx + 1,
                redact_secrets(str(exc)),
                redact_secrets(truncate_for_log(item)),
            )

    if raw_items and not valid_tests:
        raise LLMParsingError("; ".join(item_errors))

    return TestGenerationResult(generated_tests=valid_tests), item_errors


def _apply_safe_collection_defaults(
    payload: dict[str, Any],
    schema: type[BaseModel],
) -> tuple[dict[str, Any], list[str]]:
    """Populate missing empty-collection fields only when payload already matches schema shape."""
    schema_fields = set(schema.model_fields.keys())
    if not payload or not set(payload.keys()).issubset(schema_fields):
        return payload, []

    repaired = dict(payload)
    warnings: list[str] = []
    schema_name = schema.__name__

    if schema_name == "SpecializedLLMAgentResponse":
        for list_field in ("findings", "optimization_suggestions", "observations"):
            if list_field not in repaired or repaired[list_field] is None:
                repaired[list_field] = []
                warnings.append(
                    f"Recovered missing required collection field '{list_field}' with empty list"
                )
    elif schema_name == "AIReviewResult" and (
        "summary" in repaired or "findings" in repaired or "overall_risk" in repaired
    ):
            for list_field in ("findings", "optimization_suggestions"):
                if list_field not in repaired or repaired[list_field] is None:
                    repaired[list_field] = []
                    warnings.append(
                        f"Recovered missing required collection field '{list_field}' with empty list"
                    )

    return repaired, warnings


def _filter_valid_items(
    raw_items: Any,
    item_model: type[BaseModel],
    *,
    label: str,
    normalize_architecture_category: bool = False,
) -> tuple[list[Any], list[str]]:
    if not isinstance(raw_items, list):
        return [], []
    valid: list[Any] = []
    warnings: list[str] = []
    for idx, item in enumerate(raw_items):
        candidate = item
        if (
            normalize_architecture_category
            and isinstance(candidate, dict)
            and str(candidate.get("category") or "").strip().lower() == "architecture"
        ):
            candidate = {**candidate, "category": "quality"}
            warnings.append(
                f"Normalized {label} #{idx + 1} category 'architecture' to 'quality'"
            )
        try:
            valid.append(item_model.model_validate(candidate))
        except ValidationError as item_exc:
            warnings.append(
                f"Dropped invalid {label} #{idx + 1}: {item_exc.errors()[0]['msg']}"
            )
    return valid, warnings


def _validate_dict_with_safe_recovery(
    payload: dict[str, Any],
    schema: type[T],
) -> tuple[T, list[str]]:
    if schema is TestGenerationResult:
        validated, warnings = validate_test_generation_payload(payload)
        return validated, warnings  # type: ignore[return-value]

    repaired_payload, repair_warnings = _apply_safe_collection_defaults(payload, schema)
    try:
        return schema.model_validate(repaired_payload), repair_warnings
    except ValidationError as exc:
        schema_name = schema.__name__
        if schema_name == "SpecializedLLMAgentResponse" and isinstance(
            repaired_payload.get("findings"), list
        ):
            from app.schemas.multi_agent import (
                SpecializedLLMAgentResponse,
                SpecializedLLMFinding,
                SpecializedLLMOptimization,
            )

            raw_findings = repaired_payload.get("findings") or []
            raw_opts = repaired_payload.get("optimization_suggestions") or []
            raw_obs = repaired_payload.get("observations") or []

            valid_findings, f_warn = _filter_valid_items(
                raw_findings,
                SpecializedLLMFinding,
                label="finding",
                normalize_architecture_category=True,
            )
            valid_opts, o_warn = _filter_valid_items(
                raw_opts,
                SpecializedLLMOptimization,
                label="optimization",
            )
            valid_obs = [str(o) for o in (raw_obs if isinstance(raw_obs, list) else []) if o]
            item_warnings = [*repair_warnings, *f_warn, *o_warn]

            if (not raw_findings or valid_findings or valid_opts) and item_warnings:
                try:
                    recovered = SpecializedLLMAgentResponse(
                        findings=valid_findings,
                        optimization_suggestions=valid_opts,
                        observations=valid_obs,
                    )
                    return recovered, item_warnings  # type: ignore[return-value]
                except ValidationError:
                    pass

        if schema_name == "AIReviewResult" and isinstance(
            repaired_payload.get("findings"), list
        ):
            from app.schemas.agent import (
                AIReviewFinding,
                AIReviewResult,
                OptimizationSuggestion,
            )

            raw_findings = repaired_payload.get("findings") or []
            raw_opts = repaired_payload.get("optimization_suggestions") or []
            valid_findings, f_warn = _filter_valid_items(
                raw_findings,
                AIReviewFinding,
                label="finding",
            )
            valid_opts, o_warn = _filter_valid_items(
                raw_opts,
                OptimizationSuggestion,
                label="optimization",
            )
            item_warnings = [*repair_warnings, *f_warn, *o_warn]
            if (not raw_findings or valid_findings or valid_opts) and item_warnings:
                try:
                    recovered_ai = AIReviewResult(
                        summary=repaired_payload.get("summary"),
                        findings=valid_findings,
                        optimization_suggestions=valid_opts,
                        overall_risk=repaired_payload.get("overall_risk"),
                    )
                    return recovered_ai, item_warnings  # type: ignore[return-value]
                except ValidationError:
                    pass

        raise LLMParsingError(
            f"Response JSON failed {schema.__name__} validation: {exc}"
        ) from exc


def parse_and_validate_json(
    raw_output: Any,
    schema: type[T],
) -> tuple[T, list[str]]:
    """Parse and strictly validate LLM output against a Pydantic schema."""
    if isinstance(raw_output, schema):
        try:
            return schema.model_validate(raw_output), []
        except ValidationError as exc:
            raise LLMParsingError(
                f"Response failed {schema.__name__} validation: {exc}"
            ) from exc

    if isinstance(raw_output, dict):
        return _validate_dict_with_safe_recovery(raw_output, schema)

    finish_reason = extract_finish_reason(raw_output)
    refusal_text = extract_refusal_text(raw_output)
    if refusal_text or (finish_reason and finish_reason.lower() == "content_filter"):
        raise LLMRefusalError(
            f"LLM refused request (finish_reason={finish_reason}): {refusal_text or ''}"
        )

    raw_text = extract_message_text(raw_output)
    cleaned = strip_code_fences(raw_text)
    if not cleaned:
        if finish_reason and finish_reason.lower() == "length":
            raise LLMTruncatedResponseError(
                "LLM response truncated (finish_reason=length) before generating content"
            )
        raise LLMEmptyResponseError("LLM returned empty response")

    parsed: Any = None
    parse_error: json.JSONDecodeError | None = None

    candidates = [cleaned]
    repaired = repair_json_string(cleaned)
    if repaired != cleaned:
        candidates.append(repaired)
    balanced = extract_balanced_json_fragment(cleaned)
    if balanced:
        candidates.append(balanced)
        repaired_balanced = repair_json_string(balanced)
        if repaired_balanced != balanced:
            candidates.append(repaired_balanced)

    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
            break
        except json.JSONDecodeError as exc:
            parse_error = exc

    if parsed is None:
        if schema is TestGenerationResult:
            recovered_items = recover_partial_test_objects(cleaned)
            if recovered_items:
                validated, item_warnings = validate_test_generation_payload(
                    {"generated_tests": recovered_items}
                )
                if validated.generated_tests:
                    trunc_warning = (
                        "Test generation output was incomplete/truncated; "
                        f"recovered {len(validated.generated_tests)} valid test(s)"
                    )
                    logger.warning(
                        "%s | raw_preview=%s",
                        trunc_warning,
                        redact_secrets(truncate_for_log(raw_text)),
                    )
                    return validated, [trunc_warning, *item_warnings]  # type: ignore[return-value]
        elif schema.__name__ == "SpecializedLLMAgentResponse":
            rec_findings = recover_partial_objects_for_key(cleaned, "findings")
            rec_opts = recover_partial_objects_for_key(cleaned, "optimization_suggestions")
            if rec_findings or rec_opts:
                try:
                    validated_sp, sp_warnings = _validate_dict_with_safe_recovery(
                        {
                            "findings": rec_findings,
                            "optimization_suggestions": rec_opts,
                            "observations": [],
                        },
                        schema,
                    )
                    trunc_warn = (
                        "Specialist output was truncated; "
                        f"recovered {len(rec_findings)} finding(s) and {len(rec_opts)} optimization(s)"
                    )
                    return validated_sp, [trunc_warn, *sp_warnings]
                except Exception as rec_exc:  # noqa: BLE001
                    logger.debug("Partial recovery skipped: %s", redact_secrets(str(rec_exc)))
        elif schema.__name__ == "AIReviewResult":
            rec_findings = recover_partial_objects_for_key(cleaned, "findings")
            rec_opts = recover_partial_objects_for_key(cleaned, "optimization_suggestions")
            if rec_findings or rec_opts:
                try:
                    validated_ai, ai_warnings = _validate_dict_with_safe_recovery(
                        {
                            "summary": "Partial AI review recovered from truncated response.",
                            "findings": rec_findings,
                            "optimization_suggestions": rec_opts,
                            "overall_risk": "medium",
                        },
                        schema,
                    )
                    trunc_warn = (
                        "AI review output was truncated; "
                        f"recovered {len(rec_findings)} finding(s) and {len(rec_opts)} optimization(s)"
                    )
                    return validated_ai, [trunc_warn, *ai_warnings]
                except Exception as rec_exc:  # noqa: BLE001
                    logger.debug("Partial recovery skipped: %s", redact_secrets(str(rec_exc)))

        if finish_reason and finish_reason.lower() == "length":
            raise LLMTruncatedResponseError(
                f"LLM response truncated (finish_reason=length): {parse_error}"
            ) from parse_error
        if looks_like_refusal_text(cleaned):
            raise LLMRefusalError(
                f"LLM refused request: {redact_secrets(truncate_for_log(cleaned))}"
            ) from parse_error
        raise LLMInvalidJSONError(
            f"Malformed or incomplete JSON output: {parse_error}"
        ) from parse_error

    if isinstance(parsed, dict):
        return _validate_dict_with_safe_recovery(parsed, schema)
    if schema is TestGenerationResult:
        validated, warnings = validate_test_generation_payload(parsed)
        return validated, warnings  # type: ignore[return-value]
    try:
        return schema.model_validate(parsed), []
    except ValidationError as exc:
        raise LLMParsingError(
            f"Response JSON failed {schema.__name__} validation: {exc}"
        ) from exc


def _extract_failed_gen_from_dict(payload: Any) -> str | None:
    if not isinstance(payload, dict):
        return None
    error_obj = payload.get("error")
    if isinstance(error_obj, dict) and error_obj.get("failed_generation"):
        return str(error_obj["failed_generation"])
    if payload.get("failed_generation"):
        return str(payload["failed_generation"])
    return None


def extract_failed_generation_text(exc: Exception) -> str | None:
    """Extract raw 'failed_generation' or 'llm_output' from Groq/LangChain exceptions."""
    seen_ids: set[int] = set()
    curr: BaseException | None = exc
    for _ in range(4):
        if curr is None or id(curr) in seen_ids:
            break
        seen_ids.add(id(curr))

        found = _extract_failed_gen_from_dict(getattr(curr, "body", None))
        if found:
            return found

        response = getattr(curr, "response", None)
        if response is not None:
            if callable(getattr(response, "json", None)):
                try:
                    found = _extract_failed_gen_from_dict(response.json())
                    if found:
                        return found
                except Exception as json_exc:  # noqa: BLE001
                    logger.debug(
                        "response.json() failed while extracting failed_generation: %s",
                        json_exc,
                    )
            raw_resp_text = getattr(response, "text", None)
            if isinstance(raw_resp_text, str) and "failed_generation" in raw_resp_text:
                try:
                    found = _extract_failed_gen_from_dict(json.loads(raw_resp_text))
                    if found:
                        return found
                except json.JSONDecodeError:
                    pass

        llm_output = getattr(curr, "llm_output", None)
        if llm_output:
            return str(llm_output)

        message = str(curr)
        if "failed_generation" in message:
            # Handle escaped quotes inside stringified error dict (e.g. 'failed_generation': '{...}')
            match = re.search(
                r"""['"]failed_generation['"]\s*:\s*(['"])((?:\\.|(?!\1).)*)\1""",
                message,
                re.DOTALL,
            )
            if match:
                raw_val = match.group(2)
                try:
                    return raw_val.encode("utf-8").decode("unicode_escape")
                except Exception:  # noqa: BLE001
                    return raw_val
            balanced = extract_balanced_json_fragment(message.split("failed_generation", 1)[1])
            if balanced:
                return balanced

        curr = getattr(curr, "__cause__", None) or getattr(curr, "__context__", None)
    return None


def is_json_validation_or_schema_error(exc: Exception) -> bool:
    exc_name = type(exc).__name__.lower()
    if exc_name in {
        "outputparserexception",
        "validationerror",
        "jsondecodeerror",
    }:
        return True
    message = str(exc).lower()
    markers = (
        "json_validate_failed",
        "failed to validate json",
        "jsondecodeerror",
        "outputparserexception",
        "validation error",
        "response_format",
        "tool_use_failed",
    )
    return any(marker in message for marker in markers)


def build_json_mode_messages(
    prompt: ChatPromptTemplate,
    prompt_inputs: dict[str, Any],
    schema: type[BaseModel],
) -> list[BaseMessage]:
    messages = list(prompt.format_messages(**prompt_inputs))
    strict_schema = build_strict_json_schema(schema)
    schema_hint = (
        "You MUST return ONLY a valid JSON object matching this exact JSON Schema "
        "(include ALL required fields; use [] for empty arrays):\n"
        f"{json.dumps(strict_schema, separators=(',', ':'))}"
    )
    if messages and getattr(messages[0], "type", None) == "system":
        merged_system = SystemMessage(content=f"{messages[0].content}\n\n{schema_hint}")
        return [merged_system, *messages[1:]]
    return [SystemMessage(content=schema_hint), *messages]
