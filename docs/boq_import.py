"""
contracts/services/boq_import.py

Import the standard SSIP BOQ template (SSIP_BOQ_Template.xlsx) into the
existing BOQSection / BOQItem models.

Two steps, so the user can preview before anything is written:

    result = parse_boq_workbook(uploaded_file)      # pure Python, no DB
    reconcile_with_contract(result, contract)        # optional warnings
    if result.ok:
        import_boq(contract, result)                 # writes to the DB

Only the structure (Bill > Section > Item, quantity, rate, unit) is read.
Weights are computed here; Excel totals and progress columns are ignored
except as cross-checks.  The workbook must have been saved by Excel (or
LibreOffice) so linked rates have cached values.
"""
import re
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP, ROUND_DOWN
from openpyxl import load_workbook

ALLOWED_UNITS = {'m', 'm2', 'm3', 'km', 'kg', 'ton', 'No.', 'Set', 'LS', 'PS', 'Day', 'Month', '%'}
BILL_RE = re.compile(r'^Bill No\.\s*(\d+)$', re.I)
SECTION_RE = re.compile(r'^\d+\.\d+$')
ITEM_RE = re.compile(r'^\d+\.\d+\.\d+$')
CENT = Decimal('0.01')
COL = dict(no=1, desc=2, unit=3, qty=4, rate=5, total=6, ref=13, remarks=14)


class BOQImportError(Exception):
    pass


@dataclass
class ParsedSection:
    code: str
    title: str
    parent_code: str | None
    order: int


@dataclass
class ParsedItem:
    item_no: str
    section_code: str
    description: str
    unit: str
    quantity: Decimal
    unit_rate: Decimal
    amount: Decimal
    order: int
    drawing_ref: str = ''
    remarks: str = ''
    weight_pct: Decimal = Decimal('0')
    row: int = 0


@dataclass
class ParseResult:
    sections: list = field(default_factory=list)
    items: list = field(default_factory=list)
    errors: list = field(default_factory=list)     # (sheet, row, message)
    warnings: list = field(default_factory=list)
    totals: dict = field(default_factory=dict)

    @property
    def ok(self):
        return not self.errors

    def err(self, row, msg, sheet='Detail BoQ'):
        self.errors.append((sheet, row, msg))

    def warn(self, row, msg, sheet='Detail BoQ'):
        self.warnings.append((sheet, row, msg))


def _dec(v):
    if v is None or v == '' or isinstance(v, bool):
        return None
    try:
        return Decimal(str(v))
    except Exception:
        return None


def _text(v):
    return '' if v is None else str(v).strip()


def _round(d, q=CENT):
    return d.quantize(q, rounding=ROUND_HALF_UP)


def compute_weights(items):
    """Weights in %, 4 dp, adjusted (largest remainder) so they sum to exactly 100."""
    total = sum((i.amount for i in items), Decimal('0'))
    if total <= 0:
        return
    unit = Decimal('0.0001')
    raw = [i.amount / total * 100 for i in items]
    floors = [r.quantize(unit, rounding=ROUND_DOWN) for r in raw]
    short = int((Decimal('100') - sum(floors)) / unit)
    order = sorted(range(len(items)), key=lambda k: raw[k] - floors[k], reverse=True)
    for k in order[:short]:
        floors[k] += unit
    for i, w in zip(items, floors):
        i.weight_pct = w


def parse_boq_workbook(file) -> ParseResult:
    res = ParseResult()
    try:
        wb = load_workbook(file, data_only=True)
    except Exception as exc:
        res.err(0, f'Cannot open the file as an .xlsx workbook: {exc}', sheet='-')
        return res
    if 'Detail BoQ' not in wb.sheetnames:
        res.err(0, "Sheet 'Detail BoQ' not found - is this the SSIP BOQ template?", sheet='-')
        return res
    ws = wb['Detail BoQ']

    header = next((r for r in range(1, 15)
                   if _text(ws.cell(r, 1).value) == 'No.' and _text(ws.cell(r, 2).value) == 'Description'), None)
    if header is None:
        res.err(0, "Header row ('No.' / 'Description') not found in Detail BoQ.")
        return res

    section_codes, bill_codes, seen = set(), set(), set()
    order = 0
    for r in range(header + 1, ws.max_row + 1):
        raw_no = ws.cell(r, COL['no']).value
        desc = _text(ws.cell(r, COL['desc']).value)
        if isinstance(raw_no, (int, float)) and not isinstance(raw_no, bool):
            res.err(r, f'Item number {raw_no!r} is a number, not text. Format column A as Text and retype it (e.g. 1.10).')
            continue
        no = _text(raw_no)
        if not no:
            if desc.lower().startswith(('sub total', 'total')) or not desc:
                continue
            res.err(r, 'Row has a description but no item number.')
            continue

        m = BILL_RE.match(no)
        if m:
            code = m.group(1)
            order += 1
            bill_codes.add(code)
            res.sections.append(ParsedSection(code, desc.title() if desc.isupper() else desc, None, order))
            continue
        if SECTION_RE.match(no):
            order += 1
            parent = no.split('.')[0]
            if parent not in bill_codes:
                res.err(r, f"Section {no} appears before its Bill.")
            section_codes.add(no)
            res.sections.append(ParsedSection(no, desc, parent, order))
            continue
        if not ITEM_RE.match(no):
            res.err(r, f"Unrecognised number '{no}'. Expected 'Bill No. 1', '1.1' or '1.1.1'.")
            continue

        # ---- item row ----
        qty = _dec(ws.cell(r, COL['qty']).value)
        rate = _dec(ws.cell(r, COL['rate']).value)
        unit = _text(ws.cell(r, COL['unit']).value)
        if not desc and not qty:
            continue                                   # unused spare row
        if not qty:
            res.warn(r, f'{no} has a description but no quantity - not imported.')
            continue
        sec = '.'.join(no.split('.')[:2])
        problems = []
        if sec not in section_codes:
            problems.append(f'its section {sec} was not found above it')
        if no in seen:
            problems.append('duplicate item number')
        if qty <= 0:
            problems.append('quantity must be greater than 0')
        if not desc:
            problems.append('description is empty')
        if any(t in desc for t in ('[', ']', '...', '\u2026')):
            problems.append('description still contains a [placeholder] or "..."')
        if not unit:
            problems.append('unit is missing')
        elif unit not in ALLOWED_UNITS:
            problems.append(f"unit '{unit}' is not in the allowed list")
        if rate is None:
            problems.append('rate has no value (if it is a link, open and save the file in Excel first)')
        elif rate <= 0:
            problems.append('rate must be greater than 0')
        if unit in ('LS', 'PS') and qty != 1:
            problems.append(f'{unit} lines must have quantity 1')
        if problems:
            res.err(r, f'{no}: ' + '; '.join(problems))
            continue
        seen.add(no)
        amount = _round(qty * rate)
        stated = _dec(ws.cell(r, COL['total']).value)
        if stated is not None and abs(stated - amount) > CENT:
            res.err(r, f'{no}: Total Price {stated} differs from quantity x rate = {amount}.')
            continue
        if rate != _round(rate):
            res.warn(r, f'{no}: rate has more than 2 decimals and will be rounded.')
        order += 1
        res.items.append(ParsedItem(
            item_no=no, section_code=sec, description=desc, unit=unit,
            quantity=qty.quantize(Decimal('0.0001')), unit_rate=_round(rate), amount=amount,
            order=order, drawing_ref=_text(ws.cell(r, COL['ref']).value),
            remarks=_text(ws.cell(r, COL['remarks']).value), row=r))

    # many identical "rate has no value" errors almost always mean the file was never
    # recalculated (saved by a script, or opened in a viewer): report it once
    no_rate = [e for e in res.errors if 'rate has no value' in e[2]]
    if len(no_rate) > 5:
        res.errors = [e for e in res.errors if e not in no_rate]
        res.err(0, f'{len(no_rate)} lines have no rate value (first: row {no_rate[0][1]}). The linked rates were '
                   'never calculated - open the file in Excel, let it recalculate, save, and upload again.')
    if not res.items and not res.errors:
        res.err(0, 'No priced items found - the BOQ is empty.')
    if res.errors:
        return res

    # sections that ended up with no items are harmless but worth telling about
    used = {i.section_code for i in res.items}
    for s in res.sections:
        if s.parent_code and s.code not in used:
            res.warn(0, f'Section {s.code} "{s.title}" has no priced items.')

    compute_weights(res.items)
    total = sum((i.amount for i in res.items), Decimal('0'))
    res.totals['bills_total'] = total

    # cross-checks against the template's own summary
    if 'BOQ Summary' in wb.sheetnames:
        s = wb['BOQ Summary']
        sub = _dec(s['C15'].value)
        if sub is not None and abs(sub - total) > CENT:
            res.err(0, f'BOQ Summary sub-total {sub} differs from the sum of imported lines {total}. '
                       'Re-open the file in Excel, let it recalculate, save, and upload again.', sheet='BOQ Summary')
        for key, cell in (('contingency', 'C16'), ('total_excl_vat', 'C17'), ('vat', 'C18'), ('grand_total', 'C19')):
            v = _dec(s[cell].value)
            if v is not None:
                res.totals[key] = v
    return res


def reconcile_with_contract(result: ParseResult, contract):
    """Warn if the BOQ total matches neither the contract amount excl. nor incl. VAT."""
    amt = _dec(contract.contract_amount)
    candidates = [result.totals.get(k) for k in ('bills_total', 'total_excl_vat', 'grand_total')]
    if amt is not None and not any(c is not None and abs(c - amt) <= Decimal('1.00') for c in candidates):
        result.warn(0, f'Contract amount {amt} does not match the BOQ (Bills {result.totals.get("bills_total")}, '
                       f'excl. VAT {result.totals.get("total_excl_vat")}, incl. VAT {result.totals.get("grand_total")}).',
                    sheet='Contract')
    return result


def import_boq(contract, result: ParseResult, replace=False):
    """Write a validated ParseResult into BOQSection / BOQItem."""
    from django.db import transaction
    from contracts.models import BOQSection, BOQItem, PhysicalProgress, IPCLineItem

    if not result.ok:
        raise BOQImportError('The BOQ has validation errors; nothing was imported.')
    with transaction.atomic():
        if contract.boq_items.exists():
            if not replace:
                raise BOQImportError('This contract already has a BOQ. Re-import is only allowed with replace=True.')
            if (PhysicalProgress.objects.filter(boq_item__contract=contract).exists()
                    or IPCLineItem.objects.filter(boq_item__contract=contract).exists()):
                raise BOQImportError('Progress or IPC data already exists for this BOQ. '
                                     'Use a variation order instead of re-importing.')
            contract.boq_items.all().delete()
            contract.boq_sections.all().delete()

        by_code = {}
        for s in sorted(result.sections, key=lambda s: s.order):
            by_code[s.code] = BOQSection.objects.create(
                contract=contract, code=s.code, title=s.title[:255],
                parent_section=by_code.get(s.parent_code))
        has_order = 'sort_order' in {f.name for f in BOQItem._meta.get_fields()}
        objs = []
        for i in result.items:
            kw = dict(contract=contract, section=by_code[i.section_code], item_no=i.item_no,
                      description=i.description, unit=i.unit, quantity=i.quantity,
                      unit_rate_etb=i.unit_rate, total_price_etb=i.amount, weight_pct=i.weight_pct)
            if has_order:
                kw['sort_order'] = i.order
            objs.append(BOQItem(**kw))
        BOQItem.objects.bulk_create(objs)
    return len(result.sections), len(objs)
