import argparse
import json
import re
from pathlib import Path

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field

from knowledge_documents import KnowledgeKind, ProductSource
from knowledge_search import normalize
from retrieval import retrieve_product_context

DEFAULT_DATASET = Path(__file__).resolve().parent / "evaluation" / "knowledge.jsonl"


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    question: str
    sources: list[ProductSource]
    facts: list[str] = Field(default_factory=list)
    previous_question: str | None = None
    kind: KnowledgeKind | None = None


def compact(text: str) -> str:
    return re.sub(r"[\s,，]+", "", normalize(text))


def contains_facts(text: str, facts: list[str]) -> bool:
    normalized = compact(text)
    return all(compact(fact) in normalized for fact in facts)


def evaluate(path: Path, live: bool) -> dict:
    questions = [
        Question.model_validate_json(line)
        for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    if not questions or len({question.id for question in questions}) != len(questions):
        raise ValueError("Evaluation dataset must have at least one case and unique IDs")

    if live:
        from llm import ask_deepseek

    retrieval_failures = []
    answer_failures = []
    first_source_hits = 0
    matched_expected_sources = 0
    expected_source_count = 0
    live_count = 0

    for case in questions:
        history = [{"role": "user", "content": case.previous_question}] if case.previous_question else []
        result = retrieve_product_context(case.question, history, case.kind)
        expected = case.sources

        expected_source_count += len(expected)
        matched_expected_sources += sum(source in result.sources for source in expected)
        first_source_hits += bool(result.sources and result.sources[0] in expected) if expected else not result.sources
        if expected and any(source not in result.sources for source in expected):
            retrieval_failures.append({"id": case.id, "reason": "missing_source"})
        elif not expected and result.sources:
            retrieval_failures.append({"id": case.id, "reason": "unexpected_source"})
        elif not contains_facts(result.context or "", case.facts):
            retrieval_failures.append({"id": case.id, "reason": "missing_fact_in_context"})

        if live and case.facts:
            live_count += 1
            try:
                answer = ask_deepseek(case.question, history, result.context)
            except Exception as exc:
                answer_failures.append({"id": case.id, "reason": type(exc).__name__})
            else:
                if not contains_facts(answer, case.facts):
                    answer_failures.append({"id": case.id, "reason": "missing_fact_in_answer"})

    report = {
        "cases": len(questions),
        "retrieval_passed": len(questions) - len(retrieval_failures),
        "first_source_or_correct_abstention": first_source_hits,
        "expected_sources_retrieved": matched_expected_sources,
        "expected_sources": expected_source_count,
        "retrieval_failures": retrieval_failures,
    }
    if live:
        report.update({
            "live_answer_cases": live_count,
            "live_answers_passed": live_count - len(answer_failures),
            "live_answer_failures": answer_failures,
        })
    return report


def main() -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(description="Evaluate Bank Copilot knowledge retrieval")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--live", action="store_true", help="Call DeepSeek for cases with expected facts")
    args = parser.parse_args()
    report = evaluate(args.dataset, args.live)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(bool(report["retrieval_failures"] or report.get("live_answer_failures")))


if __name__ == "__main__":
    raise SystemExit(main())
