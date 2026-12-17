"""The cost of financing the car: a loan with a constant monthly payment (French amortisation), an optional final payment and
early repayments.

Pure functions, no database: `api/routes_loan.py` validates with `check()` and `check_event()`, `services/costs.py` takes the dated
costs (`cost_events()`) and the state of the loan today (`status()`), and the car book prints the same state. docs/costs.md,
«Financiación del coche».

Conventions (the usual Spanish car loan and the «multiopción» with a guaranteed future value):

* `months` is the length of the contract as the paper says it. Without a final payment there are `months` monthly payments; with
  one, `months − 1` monthly payments and the final payment (`balloon`) in month `months` («48 meses: 47 cuotas + cuota final»).
  Payment k falls on the first payment's day k − 1 months later (the 31st becomes the last day of a shorter month). When the first
  payment is the last day of its month, every payment (and S) is the last day of its month («fin de mes»: a bank that charges on
  31-03, 30-04, 31-05…), `due_date()`.
* S = the first payment's day one month earlier: the start of the first regular period. Without a signing date the money is
  received on S. With one (`signed`, the day the money was paid out):
  - signed before S: a separate interest-only charge for the days from the signing to S, on the whole amount, on day S:
    `amount × TIN × d / 365` (`day_interest()`), d = days from the signing to S.
  - signed after S: the first payment keeps its amount, but its interest is `balance × TIN × d / 365` with d = days from the
    signing to the first payment; the rest of it repays capital, so the last payment (which settles whatever is owed) comes out
    smaller.
* Monthly rate i = TIN / 12. With n monthly payments, the payment that repays `amount` with `balloon` left for month n + 1 is
  `(amount − balloon / (1 + i)^(n + 1)) · i / (1 − (1 + i)^−n)`, and `(amount − balloon) / n` with a TIN of 0.
* A typed monthly payment wins: the schedule uses it, with the monthly rate that makes those payments (and the final one) repay the
  amount exactly (found by bisection), whether or not a TIN was typed too.
* Interest of days (the broken first period, and the period where an early repayment or a cancellation falls): `day_interest()`,
  the one place that decides the day-count convention: ACT/365, balance × TIN × days / 365 (`DAY_BASE`). Checked on the owner's
  loan (08-12-2026): 36 000 € at 5,25 %, signed 20-03-2026, charged 56,96 € for the 11 days to 31-03 = 36 000 × 0,0525 × 11 / 365
  (ACT/360 would be 57,75 and i × 11/31 55,89).
* Interest of a payment = i × the balance since the previous payment, as the contract's schedule, also after an early repayment.
  The repayment pays, that day, the interest of the amount repaid for the days since the previous payment
  (`amount × TIN × d / 365`, the bank's rule, checked on the owner's loan: 5 000 € on 28-09-2026 → 20,14 €).
* Early repayments (`LoanEvent`), in date order (a payment due the same day goes first):
  - partial («amortizar»): the balance drops by the amount. «Reducir cuota» keeps the payments left and works the payment out again
    at the same rate; «reducir plazo» keeps the payment and needs fewer payments (the last one smaller; the final payment, if any,
    moves to the month after it). With a final payment, it stays as it was unless the balance is below it: then it is the balance.
  - cancel («cancelar»): the loan ends that day; what is paid is the capital owed plus the interest of the days since the previous
    payment (`old balance × TIN × d1 / 365`), or the amount typed (the bank's figure: what goes above the capital counts as interest).
    No payment and no interest after it.
  The fee of either is a percentage of the capital repaid (`fee_pct`, 0–10 %, the usual form in Spanish consumer loans) or a fixed
  amount (`fee`), and counts as a cost of the loan on its day.
* What the loan costs = interest + opening fee + linked costs (insurance and the like) + early repayment fees. The capital is not a
  cost: it is part of the purchase price.
* «TAE aproximada» (only for a loan without early repayments: it describes the contract): the yearly rate of the cash flows,
  `(1 + j)^12 − 1`, where `j` makes the amount received minus the fee and the linked costs (all paid at the start) equal to the
  present value of the payments and the final payment.
"""
from __future__ import annotations

import calendar
import datetime
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from app.i18n import _

RATE_MAX_PCT = 30.0                 # the highest TIN the sheet takes (and the highest a typed payment may imply)
_ITERATIONS = 200
_CENT = 0.005


class LoanError(ValueError):
    """A loan or a repayment whose figures do not fit together (the message is for the person, in the language of the request)."""


@dataclass(frozen=True)
class Loan:
    amount: float
    months: int                               # length of the contract (see the module's conventions)
    first_payment: datetime.date
    rate_pct: Optional[float] = None          # TIN as typed; None when only the payment is known
    payment: Optional[float] = None           # monthly payment as typed; None: computed from the TIN
    balloon: float = 0.0
    opening_fee: float = 0.0
    linked_costs: float = 0.0
    signed: Optional[datetime.date] = None    # the day the money was paid out (None: on `start`)

    @property
    def payments(self) -> int:
        """Number of monthly payments: the contract's months, but one of them is the final payment when there is one."""
        return self.months - 1 if self.balloon else self.months

    @property
    def start(self) -> datetime.date:
        """S: one month before the first payment, the start of the first regular period."""
        return due_date(self.first_payment, -1)

    @property
    def received(self) -> datetime.date:
        """When the money was received: the signing date, or S."""
        return self.signed or self.start

    def first_period(self, rate: float) -> Optional[Tuple[datetime.date, int, float]]:
        """(S, days, interest) of the days from a signing before S to S, charged on S; None when signed on S or later."""
        if self.signed is None or self.signed >= self.start:
            return None
        days = (self.start - self.signed).days
        return self.start, days, _cents(day_interest(rate, self.amount * days))


@dataclass(frozen=True)
class LoanEvent:
    date: datetime.date
    kind: str                                 # "partial" | "cancel"
    amount: Optional[float] = None            # partial: capital repaid; cancel: what was paid (None: the capital owed then)
    fee: float = 0.0                          # fixed fee (€), when `fee_pct` is None
    reduce: str = "term"                      # partial: "payment" | "term"
    id: Optional[int] = None
    fee_pct: Optional[float] = None           # fee as a % of the capital repaid

    def fee_for(self, capital: float) -> float:
        return capital * self.fee_pct / 100.0 if self.fee_pct is not None else float(self.fee or 0.0)


@dataclass(frozen=True)
class Instalment:
    number: int
    date: datetime.date
    payment: float
    interest: float
    principal: float
    balance: float                            # what is still owed after it
    final: bool = False


@dataclass
class Applied:
    """What an early repayment did."""
    event: LoanEvent
    capital_before: float                     # owed that day, before it
    paid: float                               # partial: capital repaid; cancel: everything paid
    extra: float = 0.0                        # interest paid with it: a cancellation's days (or the bank's figure above the capital)
    payment_after: Optional[float] = None     # the monthly payment from then on (None once the loan is over)
    payments_left: int = 0                    # monthly payments left after it
    issue: Optional[str] = None               # why it does not fit (it is then applied as far as it can be)
    fee: float = 0.0                          # its fee in €
    accrued: float = 0.0                      # interest of the days since the previous payment (what a cancellation pays for them)
    days: int = 0                             # days since the previous payment


@dataclass
class Plan:
    rows: List[Instalment] = field(default_factory=list)
    applied: List[Applied] = field(default_factory=list)
    timeline: List[Tuple[datetime.date, float]] = field(default_factory=list)    # (day, balance after what happened that day)
    cancelled_on: Optional[datetime.date] = None
    first_period: Optional[Tuple[datetime.date, int, float]] = None    # (S, days, interest) of a signing before S

    def balance_on(self, day: datetime.date, amount: float) -> float:
        """Capital owed at the end of `day` (after the payments and repayments of that day)."""
        out = amount
        for when, balance in self.timeline:
            if when > day:
                break
            out = balance
        return max(0.0, out)

    def payment_on(self, day: datetime.date, original: float) -> Optional[float]:
        """The monthly payment in force on `day` (None after a cancellation or once repaid in full)."""
        out: Optional[float] = original
        for a in self.applied:
            if a.event.date <= day:
                out = a.payment_after
        return out


def from_vehicle(vehicle: Any) -> Optional[Loan]:
    """The loan of the car, or None when it is not complete enough to compute (no amount, term, first payment date, or neither a
    TIN nor a payment)."""
    amount, months, first = getattr(vehicle, "loan_amount", None), getattr(vehicle, "loan_months", None), getattr(vehicle, "loan_first_payment", None)
    rate, payment = getattr(vehicle, "loan_rate_pct", None), getattr(vehicle, "loan_payment", None)
    balloon = float(getattr(vehicle, "loan_balloon", None) or 0.0)
    if not amount or amount <= 0 or not months or months < (2 if balloon else 1) or first is None or (rate is None and not payment):
        return None
    return Loan(amount=float(amount), months=int(months), first_payment=first.date() if isinstance(first, datetime.datetime) else first,
                rate_pct=None if rate is None else float(rate), payment=float(payment) if payment else None, balloon=balloon,
                opening_fee=_opening_fee(float(amount), getattr(vehicle, "loan_opening_fee_pct", None), vehicle.loan_opening_fee),
                linked_costs=float(vehicle.loan_linked_costs or 0.0),
                signed=_day(getattr(vehicle, "loan_signed", None)))


def _opening_fee(amount: float, pct: Any, fixed: Any) -> float:
    """The opening fee in €: a percentage of the amount financed (0-10 %) or a fixed amount."""
    if isinstance(pct, (int, float)) and 0 <= pct <= 10:
        return _cents(amount * pct / 100.0)
    return float(fixed or 0.0)


def _day(value: Any) -> Optional[datetime.date]:
    return value.date() if isinstance(value, datetime.datetime) else value


def event_from_row(row: Any) -> LoanEvent:
    day = row.date.date() if isinstance(row.date, datetime.datetime) else row.date
    return LoanEvent(date=day, kind=row.kind, amount=row.amount, fee=float(row.fee or 0.0), reduce=row.reduce or "term", id=row.id,
                     fee_pct=row.fee_pct)


def add_months(day: datetime.date, months: int) -> datetime.date:
    """The same day `months` later (or earlier); the 29th–31st become the last day of a shorter month."""
    total = day.year * 12 + (day.month - 1) + months
    year, month = divmod(total, 12)
    return datetime.date(year, month + 1, min(day.day, calendar.monthrange(year, month + 1)[1]))


def due_date(first: datetime.date, k: int) -> datetime.date:
    """Payment k + 1 of a schedule whose first payment is `first` (k may be negative: −1 is S). With a first payment on the last day
    of its month, the last day of each month («fin de mes»); otherwise the same day, clipped to shorter months."""
    if first.day == calendar.monthrange(first.year, first.month)[1]:
        day = add_months(datetime.date(first.year, first.month, 1), k)
        return day.replace(day=calendar.monthrange(day.year, day.month)[1])
    return add_months(first, k)


DAY_BASE = 365                      # ACT/365: the owner's bank (36 000 × 5,25 % × 11 / 365 = 56,96 €)


def day_interest(monthly_rate: float, balance_days: float) -> float:
    """Interest of a balance held for some days (`balance_days` = Σ balance × days): the day-count convention, in one place.
    TIN × balance × days / 365. Regular periods do not come here: they are i × balance."""
    return monthly_rate * 12.0 * balance_days / DAY_BASE


def _cents(value: float) -> float:
    """To the cent, as a bank charges it: the payment, each month's interest and what is owed after each payment. Checked on the
    owner's loan: with the cents the capital owed after November 2026 is the bank's 28 476,31 €; without them, 28 476,27 €."""
    return round(value + 0.0, 2)


def payment_for(amount: float, monthly_rate: float, payments: int, balloon: float = 0.0) -> float:
    """The constant monthly payment of `payments` payments, with `balloon` one month after the last (see the conventions)."""
    if monthly_rate == 0:
        return (amount - balloon) / payments
    v = 1.0 / (1.0 + monthly_rate)
    return (amount - balloon * v ** (payments + 1)) * monthly_rate / (1.0 - v ** payments)


def _present_value(payment: float, monthly_rate: float, payments: int, balloon: float) -> float:
    v = 1.0 / (1.0 + monthly_rate)
    annuity = payments if monthly_rate == 0 else (1.0 - v ** payments) / monthly_rate
    return payment * annuity + balloon * v ** (payments + 1)


def implied_monthly_rate(amount: float, payment: float, payments: int, balloon: float = 0.0) -> Optional[float]:
    """The monthly rate at which these payments repay `amount` (bisection), or None when they do not even repay it at 0 % or it
    would be above `RATE_MAX_PCT`."""
    if payment * payments + balloon < amount - _CENT:
        return None
    lo, hi = 0.0, RATE_MAX_PCT / 1200.0
    if _present_value(payment, hi, payments, balloon) > amount + _CENT:
        return None
    for _step in range(_ITERATIONS):
        mid = (lo + hi) / 2.0
        if _present_value(payment, mid, payments, balloon) > amount:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def check(amount: Optional[float], months: Optional[int], rate_pct: Optional[float], payment: Optional[float], balloon: Optional[float]) -> None:
    """Raises LoanError when the figures cannot be one loan."""
    if amount is not None and balloon and balloon > amount:
        raise LoanError(_("La cuota final no puede ser mayor que el importe financiado."))
    if balloon and months is not None and months < 2:
        raise LoanError(_("Con cuota final, el plazo tiene que ser de al menos 2 meses."))
    if amount and months and payment:
        payments = months - 1 if balloon else months
        if payment * payments + (balloon or 0.0) < amount - _CENT:
            raise LoanError(_("Con esa cuota no se devuelve el importe financiado en ese plazo: revisa la cuota, el importe y el plazo."))
        if implied_monthly_rate(amount, payment, payments, balloon or 0.0) is None:
            raise LoanError(_("Con esa cuota el interés saldría por encima del 30 %: revisa la cuota, el importe y el plazo."))


def terms(loan: Loan) -> Tuple[float, float, bool]:
    """(monthly payment, monthly rate, rate implied by a typed payment) of the contract."""
    if loan.payment:
        rate = implied_monthly_rate(loan.amount, loan.payment, loan.payments, loan.balloon)
        return loan.payment, (rate if rate is not None else 0.0), True
    rate = (loan.rate_pct or 0.0) / 1200.0
    return _cents(payment_for(loan.amount, rate, loan.payments, loan.balloon)), rate, False


def run(loan: Loan, events: Iterable[LoanEvent] = ()) -> Plan:
    """Every payment with its interest and principal, the final payment last, and what each early repayment did."""
    payment, rate, _implied = terms(loan)
    dates = [due_date(loan.first_payment, k) for k in range(loan.payments)]
    balloon = loan.balloon
    balloon_date = due_date(loan.first_payment, loan.months - 1) if balloon else None
    balance = loan.amount
    plan = Plan(first_period=loan.first_period(rate))
    queue = sorted(events, key=lambda e: (e.date, e.id or 0))
    k = number = e = 0
    previous = loan.start                     # the previous payment (or S)
    # balance × days from `previous` to `since`: a signing after S leaves the days before it out of the first payment's interest
    since = max(loan.start, loan.signed or loan.start)        # interest of the first payment runs from here (a signing after S)
    while True:
        next_pay = dates[k] if k < len(dates) else (balloon_date if balloon_date is not None and balance > _CENT else None)
        event = queue[e] if e < len(queue) else None
        if next_pay is None and event is None:
            break
        if event is not None and (next_pay is None or event.date < next_pay):
            e += 1
            if event.date < loan.received:
                plan.applied.append(Applied(event, 0.0, 0.0, issue=_("La fecha es anterior al préstamo.")))
                continue
            if plan.cancelled_on is not None:
                plan.applied.append(Applied(event, 0.0, 0.0, issue=_("El préstamo ya estaba cancelado en esa fecha.")))
                continue
            if balance <= _CENT or next_pay is None:
                plan.applied.append(Applied(event, 0.0, 0.0, issue=_("En esa fecha el préstamo ya estaba pagado.")))
                continue
            # days since the previous payment (or since the money came, before the first one; a repayment between a signing
            # before S and S has none of its own: the first period's charge covers them)
            days = max(0, (event.date - max(previous, since)).days)
            accrued = _cents(day_interest(rate, balance * days))  # what the whole capital owed earned in those days
            capital = balance
            if event.kind == "cancel":
                due = capital + accrued
                paid = due if event.amount is None else float(event.amount)
                interest = accrued if event.amount is None else max(0.0, paid - capital)
                plan.applied.append(Applied(event, capital, paid, extra=interest, payment_after=None, payments_left=0,
                                            fee=event.fee_for(capital), accrued=accrued, days=days))
                balance, dates, balloon_date, plan.cancelled_on = 0.0, dates[:k], None, event.date
                plan.timeline.append((event.date, 0.0))
                continue
            amount = float(event.amount or 0.0)
            issue = None
            if amount > capital + _CENT:
                issue = _("El importe amortizado supera el capital pendiente en esa fecha ({p0} €).", p0=f"{capital:.2f}")
                amount = capital
            # the bank's rule: the amount repaid pays its own interest for those days, that day; the payments after it are
            # regular ones on the new balance (no split of the period by days)
            extra = _cents(day_interest(rate, amount * days))
            balance = capital - amount
            remaining = dates[k:]
            if balance <= _CENT:
                balance, dates, balloon_date = 0.0, dates[:k], None
                after, left = None, 0
            else:
                balloon = min(balloon, balance) if balloon_date is not None else 0.0
                if remaining and event.reduce == "payment":
                    payment = _cents(payment_for(balance, rate, len(remaining), balloon))
                elif remaining:
                    needed = next((n for n in range(1, len(remaining) + 1) if _present_value(payment, rate, n, balloon) >= balance - _CENT), len(remaining))
                    dates = dates[:k] + remaining[:needed]
                    if balloon_date is not None:          # the month after the new last payment, on the contract's day
                        balloon_date = due_date(loan.first_payment, len(dates))
                after, left = (payment if dates[k:] else None), len(dates) - k
            plan.applied.append(Applied(event, capital, amount, extra=extra, payment_after=after, payments_left=left, issue=issue,
                                        fee=event.fee_for(amount), accrued=extra, days=days))
            plan.timeline.append((event.date, balance))
            continue
        # a regular period: i × balance; the first one after a signing later than S: the days since the signing
        interest = _cents(day_interest(rate, balance * (next_pay - since).days) if since > previous else balance * rate)
        previous = since = next_pay
        if k < len(dates):
            last = k == len(dates) - 1
            target = balloon / (1.0 + rate) if balloon_date is not None else 0.0     # owed after the last one: the final payment, less its month
            amount = _cents(balance + interest - target) if last else payment
            balance = _cents(balance - (amount - interest))
            balance = 0.0 if abs(balance) < _CENT else balance
            number += 1
            plan.rows.append(Instalment(number, dates[k], amount, interest, amount - interest, balance))
            plan.timeline.append((dates[k], balance))
            k += 1
        else:
            number += 1
            plan.rows.append(Instalment(number, balloon_date, balance + interest, interest, balance, 0.0, final=True))
            plan.timeline.append((balloon_date, 0.0))
            balance, balloon_date = 0.0, None
    return plan


def check_event(loan: Loan, events: Sequence[LoanEvent], new: LoanEvent) -> None:
    """Raises LoanError when `new` does not fit the loan and the repayments already there (or would spoil one of them)."""
    if new.kind == "partial" and not (new.amount and new.amount > 0):
        raise LoanError(_("Escribe el importe amortizado."))
    current = run(loan, events)
    before = {id(a.event) for a in current.applied if a.issue}
    for a in run(loan, [*events, new]).applied:
        if a.issue and (a.event is new or id(a.event) not in before):
            raise LoanError(a.issue)
    if new.date > max([r.date for r in current.rows] + [loan.first_payment]):
        raise LoanError(_("La fecha queda después de la última cuota del préstamo."))


def apr_pct(loan: Loan) -> Optional[float]:
    """«TAE aproximada» of the contract in % (see the conventions), or None when the money received after the fees is not positive.
    The cash flows are the contract's schedule, in months from the day the money was received: the payments, the final payment and
    the interest of a first period before S."""
    plan = run(loan)
    received = loan.amount - loan.opening_fee - loan.linked_costs
    if received <= 0:
        return None
    month = max(1, (loan.first_payment - loan.start).days)
    if loan.signed is not None and loan.signed < loan.start:
        shift = (loan.start - loan.signed).days / max(1, (loan.start - due_date(loan.first_payment, -2)).days)     # payments come later
    elif loan.signed is not None:
        shift = -(loan.signed - loan.start).days / month                                                       # … or sooner
    else:
        shift = 0.0
    flows = [(r.number + shift, r.payment) for r in plan.rows]
    if plan.first_period:
        flows.append((shift, plan.first_period[2]))

    def npv(j: float) -> float:
        return received - sum(amount / (1.0 + j) ** t for t, amount in flows)

    lo, hi = -0.5, 1.0
    if npv(lo) > 0 or npv(hi) < 0:
        return None
    for _step in range(_ITERATIONS):
        mid = (lo + hi) / 2.0
        if npv(mid) < 0:
            lo = mid
        else:
            hi = mid
    return ((1.0 + (lo + hi) / 2.0) ** 12 - 1.0) * 100.0


def cost_events(loan: Loan, today: datetime.date, events: Iterable[LoanEvent] = ()) -> List[Tuple[datetime.date, float]]:
    """What the loan has cost so far, dated: the opening fee and the linked costs on the first payment's day, the interest of each
    payment already due (today included) on its day, and each early repayment's fee (and what a cancellation paid above the
    capital) on its day. The capital is left out: it is part of the purchase price."""
    plan = run(loan, events)
    out: List[Tuple[datetime.date, float]] = []
    if plan.first_period and plan.first_period[0] <= today:            # the days from the signing to S, on S
        out.append((plan.first_period[0], plan.first_period[2]))
    if loan.first_payment <= today and (loan.opening_fee or loan.linked_costs):
        out.append((loan.first_payment, loan.opening_fee + loan.linked_costs))
    out += [(row.date, row.interest) for row in plan.rows if row.date <= today and row.interest > 0]
    out += [(a.event.date, a.fee + a.extra) for a in plan.applied if a.event.date <= today and (a.fee or a.extra)]
    return sorted(out, key=lambda x: x[0])


def balance_on(loan: Loan, events: Iterable[LoanEvent], day: datetime.date) -> float:
    """Capital owed at the end of `day`."""
    return round(run(loan, events).balance_on(day, loan.amount), 2)


def owed_on(loan: Loan, events: Sequence[LoanEvent], day: datetime.date) -> Optional[Dict[str, Any]]:
    """What a cancellation on `day` would pay: the capital owed and, apart, the interest of the days since the previous payment
    (None when the loan is not running that day)."""
    probe = LoanEvent(day, "cancel", None)
    done = next(a for a in run(loan, [*events, probe]).applied if a.event is probe)
    if done.issue:
        return None
    return {"capital": round(done.capital_before, 2), "interest": round(done.accrued, 2), "days": done.days}


def _interest_total(plan: Plan) -> float:
    """All the interest of a plan: its payments', what its repayments paid with them and a first period before S."""
    return sum(r.interest for r in plan.rows) + sum(a.extra for a in plan.applied) + (plan.first_period[2] if plan.first_period else 0.0)


def _regular(plan: Plan) -> List[Instalment]:
    return [r for r in plan.rows if not r.final]


def preview_repayment(loan: Loan, events: Sequence[LoanEvent], day: datetime.date, amount: float, fee: float = 0.0,
                      fee_pct: Optional[float] = None) -> Dict[str, Any]:
    """«¿Y si amortizo?»: what a partial repayment of `amount` on `day` would do, without keeping it, both ways («reducir plazo»,
    `term`, and «reducir cuota», `payment`). What is paid that day (the amount, the interest of its days and the fee, the same either
    way) and, for each way, the interest saved against not repaying, the payments saved, the monthly payment from then on and the last
    payment. The same `run()` as when it is saved: the figures are the ones the loan shows once it is. Raises LoanError when it does
    not fit (`check_event`)."""
    before = run(loan, events)
    original = terms(loan)[0]
    current = before.payment_on(day, original)
    regular_before = _regular(before)
    out: Dict[str, Any] = {"date": day.isoformat(), "modes": {}}
    for reduce in ("term", "payment"):
        new = LoanEvent(date=day, kind="partial", amount=amount, fee=fee, reduce=reduce, fee_pct=fee_pct)
        if reduce == "term":                      # whether it fits does not depend on the way
            check_event(loan, events, new)
        plan = run(loan, [*events, new])
        done = next(a for a in plan.applied if a.event is new)
        regular = _regular(plan)
        final = next((r for r in plan.rows if r.final), None)
        out.update({
            "capital_before": round(done.capital_before, 2), "amount": round(done.paid, 2), "days": done.days,
            "interest": round(done.extra, 2), "fee": round(done.fee, 2), "fee_pct": fee_pct,
            "total": round(done.paid + done.extra + done.fee, 2),
            "payment_before": round(current, 2) if current is not None else None,
            "payments_left_before": sum(1 for r in regular_before if r.date > day),
            "last_payment_before": regular_before[-1].date.isoformat() if regular_before else None,
        })
        out["modes"][reduce] = {
            "interest_saved": round(_interest_total(before) - _interest_total(plan), 2),
            "payments_saved": max(0, len(regular_before) - len(regular)),
            "payments_left": done.payments_left,
            "payment": round(done.payment_after, 2) if done.payment_after is not None else None,
            "paid_off": done.capital_before - done.paid <= _CENT,          # the whole capital owed: no payment after it
            "last_payment": regular[-1].date.isoformat() if regular and done.payments_left else None,
            "balloon": round(final.payment, 2) if final else None,
            "balloon_date": final.date.isoformat() if final else None,
        }
    return out


def status(loan: Loan, today: datetime.date, events: Sequence[LoanEvent] = ()) -> Dict[str, Any]:
    """The loan as of `today` (a local calendar day): the figures of the Financiación card of Costes and of the car book."""
    original, rate, implied = terms(loan)
    plan = run(loan, events)
    rows = plan.rows
    regular = [r for r in rows if not r.final]
    final = next((r for r in rows if r.final), None)
    paid = [r for r in rows if r.date <= today]
    applied_done = [a for a in plan.applied if a.event.date <= today and not (a.paid == 0 and a.issue)]
    fees = loan.opening_fee + loan.linked_costs
    started = loan.first_payment <= today
    early_fees = sum(a.fee for a in plan.applied if not (a.paid == 0 and a.issue))
    first = plan.first_period                  # (S, days, interest) of a signing before S
    first_due = bool(first and first[0] <= today)
    interest_total = _interest_total(plan)
    interest_paid = sum(r.interest for r in paid) + sum(a.extra for a in applied_done) + (first[2] if first_due else 0.0)
    current = plan.payment_on(today, original)
    apr = apr_pct(loan) if not events else None
    contract = run(loan)
    original_interest = sum(r.interest for r in contract.rows) + (first[2] if first else 0.0)
    last_date = max([r.date for r in rows] + [a.event.date for a in plan.applied if not a.issue] or [loan.first_payment])
    return {
        "amount": round(loan.amount, 2), "months": loan.months,
        "payment": round(current, 2) if current is not None else None,
        "original_payment": round(original, 2),
        "tin_pct": round(rate * 1200.0, 3) if implied and loan.rate_pct is None else loan.rate_pct,
        "tin_from_payment": implied and loan.rate_pct is None,       # the TIN was worked out from the typed payment
        "apr_pct": round(apr, 2) if apr is not None else None,       # only without early repayments: it describes the contract
        "first_payment": loan.first_payment.isoformat(),
        "signed": loan.signed.isoformat() if loan.signed else None,
        # «Intereses del primer periodo (N días)»: from a signing before S to S, charged on S
        "first_period": {"from": loan.signed.isoformat(), "date": first[0].isoformat(), "days": first[1], "interest": round(first[2], 2)}
        if first else None,
        "last_payment": regular[-1].date.isoformat() if regular else None,
        "balloon": round(final.payment, 2) if final else None,
        "balloon_date": final.date.isoformat() if final else None,
        "payments_total": len(regular), "payments_made": sum(1 for r in paid if not r.final),
        "balloon_paid": bool(final and final.date <= today),
        "finished": last_date <= today,
        "not_started": not started,
        "cancelled_on": plan.cancelled_on.isoformat() if plan.cancelled_on else None,
        "paid_to_date": round(sum(r.payment for r in paid) + (fees if started else 0.0)
                              + sum(a.paid + a.fee + (a.extra if a.event.kind == "partial" else 0.0) for a in applied_done)    # a cancellation's paid has its interest
                              + (first[2] if first_due else 0.0), 2),
        "interest_paid": round(interest_paid, 2),
        "interest_total": round(interest_total, 2),
        "interest_saved": round(original_interest - interest_total, 2) if events else None,
        # monthly payments the contract had and this plan no longer has («reducir plazo», a cancellation); 0 without repayments
        "payments_saved": max(0, sum(1 for r in contract.rows if not r.final) - len(regular)) if events else 0,
        "pending_capital": round(plan.balance_on(today, loan.amount), 2),
        "opening_fee": round(loan.opening_fee, 2), "linked_costs": round(loan.linked_costs, 2),
        "early_fees": round(early_fees, 2),
        "cost_total": round(interest_total + fees + early_fees, 2),
        "cost_to_date": round(sum(amount for _day, amount in cost_events(loan, today, events)), 2),
        "events": [{"id": a.event.id, "date": a.event.date.isoformat(), "kind": a.event.kind,
                    "amount": round(a.paid, 2), "typed_amount": a.event.amount, "fee": round(a.fee, 2), "fee_pct": a.event.fee_pct,
                    "reduce": a.event.reduce, "accrued": round(a.accrued, 2), "days": a.days,
                    "capital_before": round(a.capital_before, 2),
                    "payment_after": round(a.payment_after, 2) if a.payment_after is not None else None,
                    "payments_left": a.payments_left, "issue": a.issue} for a in plan.applied],
    }
