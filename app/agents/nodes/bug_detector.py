from app.agents.state import CodeReviewState


def bug_detector_node(state: CodeReviewState)-> dict:
    "Bug Detetor Node"

    findings = state.get("static_findings" , [])

    bug_findings = [
        finding for finding in findings
        if finding.get("category", "").lower() in ["bug" , "correctness"]
    ]

    quality_findings = [
        finding for finding in findings
        if finding.get("category", "").lower() == "code_quality"
    ]

    return {
        "bug_findings": bug_findings,
        "quality_findings": quality_findings
    }