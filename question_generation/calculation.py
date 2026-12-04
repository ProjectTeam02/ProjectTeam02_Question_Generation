"""Closed, deterministic calculation checks; no generated expression is executed."""

from __future__ import annotations

import re
from decimal import Decimal, localcontext

from schemas.question_generation import CalculationContext, CalculationStatus, CheckIssue, Question

_NUMBER = r"(?:[0-9]+|[1-9][0-9]{0,2}(?:,[0-9]{3})+)"
_COMPOUND_STEM = re.compile(
    rf"원금\s+(?P<principal>(?:{_NUMBER}\s*만\s*)?(?:{_NUMBER}\s*)?원)을\s*"
    r"연\s*(?P<percent>[0-9]+(?:\.[0-9]{1,8})?)\s*%로\s*"
    r"(?P<years>[0-9]+)년간\s*예금합니다\.\s*"
    r"매년\s*말\s*이자를\s*원금에\s*합산하고\s*"
    r"세금·수수료는\s*없을\s*때\s*만기\s*원리금은\s*얼마인가요\?"
)


def _issue(
    code: str, message: str, suggestion: str, field: str = "candidate.question"
) -> CheckIssue:
    return CheckIssue(code=code, field=field, message=message, suggestion=suggestion)


def _normalize(value: str) -> str:
    import unicodedata

    return " ".join(unicodedata.normalize("NFC", value).split()).casefold()


def _won_amount(text: str) -> Decimal | None:
    match = re.fullmatch(r"\s*((?:0|[1-9][0-9]*|[1-9][0-9]{0,2}(?:,[0-9]{3})+))\s*원\s*", text)
    return Decimal(match.group(1).replace(",", "")) if match else None


def _stem_parameters(text: str) -> tuple[Decimal, Decimal, int] | None:
    """Read only the registered annual-compounding Korean sentence template."""
    match = _COMPOUND_STEM.fullmatch(_normalize(text))
    if match is None:
        return None
    principal = re.fullmatch(
        rf"(?:(?P<man>{_NUMBER})\s*만\s*)?(?:(?P<won>{_NUMBER})\s*)?원",
        match.group("principal"),
    )
    if principal is None or not (principal.group("man") or principal.group("won")):
        return None
    man = Decimal((principal.group("man") or "0").replace(",", ""))
    won = Decimal((principal.group("won") or "0").replace(",", ""))
    return (
        man * 10_000 + won,
        Decimal(match.group("percent")) / 100,
        int(match.group("years")),
    )


def _looks_like_calculation(question: Question) -> bool:
    """Keep the initial non-calculation scope conservatively quantitative-free.

    A keyword such as '계산' is insufficient: '2년 후 받는 금액은?' also
    requires arithmetic. Qualitative questions containing numeric examples are
    intentionally unsupported until a registered checker can verify them.
    """
    import unicodedata

    text = unicodedata.normalize(
        "NFKC", "\n".join([question.question, *(choice.text for choice in question.choices)])
    )
    if any(unicodedata.category(character).startswith("N") for character in text):
        return True
    if any(symbol in text for symbol in "=+−×÷*/%^<>"):
        return True
    native = (
        r"(?:한|두|세|네|다섯|여섯|일곱|여덟|아홉|열|스무|스물|서른|마흔|"
        r"쉰|예순|일흔|여든|아흔|몇)"
    )
    cardinal = rf"(?:[영공일이삼사오육칠팔구십백천만억조]+|{native}|반)"
    particles = (
        r"(?:으로|에서|부터|까지|보다|동안|정도|간|후|뒤|전|씩|당|쯤|"
        r"의|이|가|을|를|은|는|에|도|만)"
    )
    # A number must begin a token. Otherwise '금액만 해당' matches '만 해'.
    # '해' is a year counter only after a native number, not in '이해/반해'.
    # Recognize common Korean particles without matching the start of a noun.
    quantity = re.compile(
        rf"(?<![가-힣A-Za-z0-9])(?P<amount>{cardinal})\s*"
        rf"(?P<unit>퍼센트|개월|시간|주일|프로|원|년|달|일|주|분|초|회|배)"
        rf"{particles}{{0,2}}(?![가-힣])"
        rf"|(?<![가-힣A-Za-z0-9]){native}\s*해{particles}{{0,2}}(?![가-힣])"
    )
    for match in quantity.finditer(text):
        if match.group("amount") is not None:
            compact = match.group("amount") + match.group("unit")
            # Korean dates use '이 일/삼 일' or '이틀/사흘'. '두 일을'
            # counts tasks, not days; likewise '한 일' refers to work done.
            if match.group("unit") == "일" and re.fullmatch(native, match.group("amount")):
                continue
            if (
                match.group("unit") == "일"
                and match.group("amount") == "이"
                and re.fullmatch(r"이\s+일(?:을|은|이|도|만)", match.group())
            ):
                continue  # Demonstrative '이 일을': this task, not a two-day period.
            # Ordinary nouns such as '공원에서' and '사회' are not quantities.
            if compact in {"공원", "사회", "영원", "구분", "세분"} and compact in match.group():
                continue
        return True
    return False


def check_calculation(
    question: Question, context: CalculationContext
) -> tuple[CalculationStatus, list[CheckIssue]]:
    if context.kind == "NON_CALCULATION":
        if _looks_like_calculation(question):
            return "NOT_RUN", [
                _issue(
                    "CALCULATION_CHECK_NOT_SUPPORTED",
                    "비계산 출제 범위의 문제나 선택지에 수량·수식 표현이 포함됐습니다.",
                    "지원 계산 조건을 지정하거나 숫자·수량·수식 없는 문항으로 생성하세요.",
                )
            ]
        return "NOT_APPLICABLE", []

    if any(
        value is None
        for value in (
            context.expectedQuestion,
            context.principal,
            context.annualRate,
            context.years,
        )
    ):
        return "NOT_RUN", [
            _issue(
                "CALCULATION_CONTEXT_MISSING",
                "독립 검산에 필요한 확정 문제·원금·이율·기간이 부족합니다.",
                "LLM이 아닌 애플리케이션의 신뢰된 계산 조건을 모두 제공하세요.",
            )
        ]
    if _normalize(question.question) != _normalize(context.expectedQuestion or ""):
        return "NOT_RUN", [
            _issue(
                "CALCULATION_STEM_MISMATCH",
                "생성된 문제가 등록된 계산 조건의 문제 본문과 다릅니다.",
                "확정된 문제 본문을 그대로 사용하거나 해당 계산 유형의 검산 어댑터를 구현하세요.",
            )
        ]

    parameters = _stem_parameters(question.question)
    if parameters is None:
        return "NOT_RUN", [
            _issue(
                "CALCULATION_TEMPLATE_UNSUPPORTED",
                "현재 복리 검산기가 지원하는 확정 문제 문장 형식이 아닙니다.",
                "예시와 같은 연 단위 복리 문장 형식을 사용하거나 검산 어댑터를 확장하세요.",
            )
        ]
    if parameters != (Decimal(context.principal), Decimal(context.annualRate), context.years):
        return "ERROR", [
            _issue(
                "CALCULATION_CONTEXT_MISMATCH",
                "문제 본문의 원금·연이율·기간이 요청의 검산 파라미터와 다릅니다.",
                "문항을 통과시키지 말고 애플리케이션의 확정 계산 조건을 먼저 바로잡으세요.",
                "requestContext.calculationContext",
            )
        ]

    with localcontext() as arithmetic:
        # At most 10 decimal rate places * 100 years, plus bounded principal.
        arithmetic.prec = 1200
        expected = (
            Decimal(context.principal) * (Decimal(1) + Decimal(context.annualRate)) ** context.years
        )
    if expected != expected.to_integral_value():
        return "NOT_RUN", [
            _issue(
                "ROUNDING_NOT_SUPPORTED",
                "계산 결과에 원 미만 금액이 있으나 초기 검산기는 반올림을 지원하지 않습니다.",
                "정수 원으로 정확히 계산되는 조건을 쓰거나 명시적인 반올림 검산 규칙을 추가하세요.",
            )
        ]
    amounts = {choice.choiceNo: _won_amount(choice.text) for choice in question.choices}
    if any(value is None for value in amounts.values()):
        return "NOT_RUN", [
            _issue(
                "CALCULATION_CHOICE_FORMAT_UNSUPPORTED",
                "초기 검산기는 모든 선택지가 숫자와 원 단위로 표현된 경우만 지원합니다.",
                "예를 들어 1,102,500원처럼 선택지를 통일하세요.",
                "candidate.choices",
            )
        ]
    matching = [number for number, amount in amounts.items() if amount == expected]
    if matching != [question.correctChoiceNo]:
        return "FAIL", [
            _issue(
                "CALCULATION_ERROR",
                "독립 복리 계산 결과와 유일한 정답 선택지가 일치하지 않습니다.",
                "원금 × (1 + 연이율)^기간으로 다시 계산하고 문항 전체를 일관되게 수정하세요.",
                "candidate.correctChoiceNo",
            )
        ]
    return "PASS", []
