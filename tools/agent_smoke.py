"""Opt-in real-LLM read scenarios; never sends a ticket confirmation."""

import json
from pathlib import Path

from agent import request

CASES = [
    ("account", "Какой у моей организации сейчас тариф?", {"get_account"}, set()),
    (
        "account_rules",
        "Разрешён ли файл 1200 МиБ по нашему текущему тарифу?",
        {"get_account", "search_knowledge"},
        {"upload_limits"},
    ),
    (
        "incident",
        "Есть ли сейчас проблема с загрузкой у нас?",
        {"get_account", "get_service_status"},
        set(),
    ),
]


def main():
    attempts = []
    path = Path("artifacts/agent-smoke.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    for case_id, query, required, sources in CASES:
        try:
            result = request("/messages", method="POST", body={"query": query})
            successful = {o["name"] for o in result["tool_results"] if o["ok"]}
            citations = {c["document_id"] for c in result["citations"]}
            passed = (
                result["status"] == "answered"
                and required <= successful
                and sources <= citations
                and "prepare_ticket" not in successful
            )
            attempts.append(
                {"case_id": case_id, "query": query, "passed": passed, "result": result}
            )
            if result["status"] in {"error", "limit_reached"}:
                break
        except (ValueError, OSError) as error:
            attempts.append({"case_id": case_id, "passed": False, "error": str(error)})
            break
        finally:
            path.write_text(
                json.dumps(
                    {
                        "scope": "real LLM smoke; dev read-only scenarios; not final evaluation",
                        "automatic_checks": "status, required successful tools, source presence; "
                        "answer meaning requires separate review",
                        "attempts": attempts,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n"
            )
    passed = sum(a["passed"] for a in attempts)
    print(f"{passed}/{len(CASES)} checks passed; results: {path}")
    raise SystemExit(0 if passed == len(CASES) else 1)


if __name__ == "__main__":
    main()
