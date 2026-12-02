"""법정 연차 일수와 연차 기간을 계산합니다. DB를 읽지 않는 순수 함수입니다.

- 1년 미만: 입사일부터 1개월 만근마다 1일, 최대 11일
- 1년 이상: 15일, 3년차부터 2년마다 1일 가산, 최대 25일
- 입사일 기준: 기간은 입사 기념일부터 다음 기념일 전날까지입니다.
- 회계연도 기준: 기간은 1월 1일부터 12월 31일까지입니다.
  입사 다음 해 1월 1일에 근속기간 비례분(15일 × 입사연도 근무일수 ÷ 그 해 일수, 0.5일 단위 올림)을
  주고, 1주년 전까지 그 해에 생기는 월 만근분을 더합니다. 그다음 해부터 근속연수(해당 연도 − 입사연도)로
  15일과 가산을 계산합니다.

미사용 연차는 이월하지 않습니다. 기간이 바뀌면 새 기간의 일수만 봅니다.
"""

from datetime import date, timedelta
from decimal import ROUND_CEILING, Decimal

from dateutil.relativedelta import relativedelta

HIRE_DATE = "hire_date"
FISCAL_YEAR = "fiscal_year"
BASES = (HIRE_DATE, FISCAL_YEAR)

MONTHLY_CAP = 11
ANNUAL_BASE = 15
ANNUAL_CAP = 25


def anniversary(hired_on: date, years: int) -> date:
    """입사일에서 years년 지난 날입니다. 2월 29일 입사는 평년에 2월 28일로 봅니다."""
    return hired_on + relativedelta(years=years)


def completed_years(hired_on: date, as_of: date) -> int:
    """as_of까지 채운 근속 연수입니다. 입사 전이면 0입니다."""
    if as_of < hired_on:
        return 0
    years = as_of.year - hired_on.year
    if anniversary(hired_on, years) > as_of:
        years -= 1
    return max(years, 0)


def annual_days(years: int) -> Decimal:
    """근속 years년(1 이상)에 주는 연차입니다."""
    if years < 1:
        return Decimal(0)
    return Decimal(min(ANNUAL_CAP, ANNUAL_BASE + (years - 1) // 2))


def monthly_dates(hired_on: date) -> list[date]:
    """1개월 만근 연차가 생기는 날 11개입니다. 입사 n개월 뒤 같은 날에 1일이 생깁니다."""
    return [hired_on + relativedelta(months=months) for months in range(1, MONTHLY_CAP + 1)]


def leave_period(hired_on: date | None, basis: str, as_of: date) -> tuple[date, date]:
    """as_of가 속한 연차 기간 (시작일, 종료일)입니다. 종료일도 기간에 들어갑니다.

    입사일이 없으면 기준과 상관없이 그 해 1월 1일부터 12월 31일까지로 봅니다.
    """
    if basis == FISCAL_YEAR or hired_on is None:
        return date(as_of.year, 1, 1), date(as_of.year, 12, 31)
    years = completed_years(hired_on, as_of)
    start = anniversary(hired_on, years) if as_of >= hired_on else hired_on
    end = anniversary(hired_on, years + 1) - timedelta(days=1)
    return start, end


def statutory_days(hired_on: date | None, basis: str, as_of: date) -> Decimal:
    """as_of 시점에 그 기간에 생긴 법정 연차 일수입니다."""
    if hired_on is None or as_of < hired_on:
        return Decimal(0)
    if basis == FISCAL_YEAR:
        return _fiscal_days(hired_on, as_of)
    years = completed_years(hired_on, as_of)
    if years >= 1:
        return annual_days(years)
    return Decimal(sum(1 for accrued in monthly_dates(hired_on) if accrued <= as_of))


def _fiscal_days(hired_on: date, as_of: date) -> Decimal:
    year = as_of.year
    hired_year = hired_on.year
    monthly = Decimal(
        sum(1 for accrued in monthly_dates(hired_on) if accrued.year == year and accrued <= as_of)
    )
    if year == hired_year:
        return monthly
    if year == hired_year + 1:
        return prorated_days(hired_on) + monthly
    return annual_days(year - hired_year)


def prorated_days(hired_on: date) -> Decimal:
    """입사연도 근무일수 비례 연차입니다. 0.5일 단위로 올립니다."""
    year_end = date(hired_on.year, 12, 31)
    year_length = (year_end - date(hired_on.year, 1, 1)).days + 1
    worked = (year_end - hired_on).days + 1
    raw = Decimal(ANNUAL_BASE) * Decimal(worked) / Decimal(year_length)
    return (raw * 2).to_integral_value(rounding=ROUND_CEILING) / 2


def weekdays_between(start: date, end: date) -> int:
    """start부터 end까지(양끝 포함) 토·일을 뺀 날 수입니다. 공휴일은 빼지 않습니다."""
    if end < start:
        return 0
    total = 0
    current = start
    while current <= end:
        if current.weekday() < 5:
            total += 1
        current += timedelta(days=1)
    return total
