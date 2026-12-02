from datetime import date
from decimal import Decimal

from django.test import SimpleTestCase

from leave.accrual import (
    FISCAL_YEAR,
    HIRE_DATE,
    leave_period,
    prorated_days,
    statutory_days,
    weekdays_between,
)


class HireDateBasisTests(SimpleTestCase):
    def test_first_year_adds_one_day_per_full_month(self):
        hired = date(2026, 3, 2)
        self.assertEqual(statutory_days(hired, HIRE_DATE, date(2026, 4, 1)), Decimal(0))
        self.assertEqual(statutory_days(hired, HIRE_DATE, date(2026, 4, 2)), Decimal(1))
        self.assertEqual(statutory_days(hired, HIRE_DATE, date(2026, 6, 2)), Decimal(3))
        self.assertEqual(statutory_days(hired, HIRE_DATE, date(2027, 2, 2)), Decimal(11))
        self.assertEqual(statutory_days(hired, HIRE_DATE, date(2027, 3, 1)), Decimal(11))

    def test_full_years_get_fifteen_plus_one_every_two_years_up_to_25(self):
        hired = date(2020, 3, 2)
        self.assertEqual(statutory_days(hired, HIRE_DATE, date(2021, 3, 2)), Decimal(15))
        self.assertEqual(statutory_days(hired, HIRE_DATE, date(2022, 3, 2)), Decimal(15))
        self.assertEqual(statutory_days(hired, HIRE_DATE, date(2023, 3, 2)), Decimal(16))
        self.assertEqual(statutory_days(hired, HIRE_DATE, date(2025, 3, 2)), Decimal(17))
        self.assertEqual(statutory_days(date(2000, 1, 1), HIRE_DATE, date(2026, 6, 1)), Decimal(25))

    def test_period_runs_from_anniversary_to_the_day_before_next(self):
        hired = date(2024, 3, 2)
        self.assertEqual(
            leave_period(hired, HIRE_DATE, date(2024, 12, 1)),
            (date(2024, 3, 2), date(2025, 3, 1)),
        )
        self.assertEqual(
            leave_period(hired, HIRE_DATE, date(2026, 3, 2)),
            (date(2026, 3, 2), date(2027, 3, 1)),
        )

    def test_missing_or_future_hire_date_gives_zero(self):
        self.assertEqual(statutory_days(None, HIRE_DATE, date(2026, 1, 1)), Decimal(0))
        self.assertEqual(statutory_days(date(2027, 1, 1), HIRE_DATE, date(2026, 1, 1)), Decimal(0))
        self.assertEqual(
            leave_period(None, HIRE_DATE, date(2026, 5, 5)),
            (date(2026, 1, 1), date(2026, 12, 31)),
        )


class FiscalYearBasisTests(SimpleTestCase):
    def test_period_is_calendar_year(self):
        self.assertEqual(
            leave_period(date(2024, 3, 2), FISCAL_YEAR, date(2026, 7, 1)),
            (date(2026, 1, 1), date(2026, 12, 31)),
        )

    def test_hire_year_counts_monthly_days_only(self):
        hired = date(2025, 7, 1)
        self.assertEqual(statutory_days(hired, FISCAL_YEAR, date(2025, 12, 31)), Decimal(5))

    def test_next_year_gets_prorated_days_plus_remaining_monthly_days(self):
        hired = date(2025, 7, 1)
        # 184/365 × 15 = 7.56 → 8, 2026-01-01 ~ 2026-06-01 월 만근 6일
        self.assertEqual(prorated_days(hired), Decimal(8))
        self.assertEqual(statutory_days(hired, FISCAL_YEAR, date(2026, 1, 1)), Decimal(9))
        self.assertEqual(statutory_days(hired, FISCAL_YEAR, date(2026, 12, 31)), Decimal(14))

    def test_later_years_use_service_years(self):
        hired = date(2025, 7, 1)
        self.assertEqual(statutory_days(hired, FISCAL_YEAR, date(2027, 1, 1)), Decimal(15))
        self.assertEqual(statutory_days(hired, FISCAL_YEAR, date(2028, 1, 1)), Decimal(16))

    def test_january_first_hire_matches_hire_date_basis(self):
        hired = date(2025, 1, 1)
        self.assertEqual(statutory_days(hired, FISCAL_YEAR, date(2026, 1, 1)), Decimal(15))
        self.assertEqual(statutory_days(hired, HIRE_DATE, date(2026, 1, 1)), Decimal(15))

    def test_prorated_days_round_up_to_half_days(self):
        self.assertEqual(prorated_days(date(2025, 12, 1)), Decimal("1.5"))


class WeekdayTests(SimpleTestCase):
    def test_weekends_are_skipped(self):
        # 2026-11-27 금 ~ 2026-11-30 월
        self.assertEqual(weekdays_between(date(2026, 11, 27), date(2026, 11, 30)), 2)
        self.assertEqual(weekdays_between(date(2026, 11, 28), date(2026, 11, 29)), 0)
