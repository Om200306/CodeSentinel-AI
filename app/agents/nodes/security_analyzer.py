from app.agents.state import CodeReviewState


def security_analyzer_node(state:CodeReviewState)-> dict:
    "Security Analyzer Node"

    findings = state.get('static_findings' , [])
    security_findings = []
    for finding in findings:
        if finding.get("category" , "").lower() == "security":
            security_findings.append(finding)

    return {
        "security_findings" : security_findings
    }