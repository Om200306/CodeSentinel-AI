from app.agents.state import CodeReviewState
from app.services.diff_parser import get_added_lines


def pr_comment_generator_node(state: CodeReviewState):

    files = state.get("pr_files", [])
    report = state.get("report", {})

    all_findings = (
        report.get("static_findings", [])
        + report.get("ai_findings", [])
    )

    review_comments = []

    for file in files:

        file_path = file.get("filename")
        patch = file.get("patch")

        added_lines = get_added_lines(patch)

        if not added_lines:
            continue

        file_findings = [
            finding
            for finding in all_findings
            if finding.get("file_path") == file_path
        ]

        for finding in file_findings:

            line = finding.get("line")

            if line is None:
                continue

            try:
                line = int(line)
            except (ValueError, TypeError):
                continue

            # Only comment on lines added in this PR.
            if line not in added_lines:
                continue

            severity = str(
                finding.get("severity", "info")
            ).lower()

            title = finding.get(
                "title",
                "Code review finding"
            )

            description = finding.get(
                "description",
                "Potential issue detected."
            )

            recommendation = finding.get(
                "recommendation",
                "Review this implementation."
            )

            review_comments.append({
                "file_path": file_path,
                "line": line,
                "side": "RIGHT",
                "severity": severity,
                "title": title,
                "body": (
                    f"**{title}**\n\n"
                    f"{description}\n\n"
                    f"**Recommendation:** {recommendation}"
                ),
                "suggestion": finding.get("suggestion")
            })

    return {
        "review_comments": review_comments
    }
