"""
contracts/services/boq_import.py

Import the standard SSIP BOQ template (SSIP_BOQ_Template.xlsx) into the
BOQSection / BOQItem models. Only that template is accepted.

Two steps, so the user can preview before anything is written:

    result = parse_boq_workbook(uploaded_file)          # no database access
    preview = build_preview(result, contract)           # sections, items, total, contract comparison
    if result.ok:
        import_boq(contract, result, user=..., file_name=..., replace=...)

Only the structure (Bill > Section > Item, quantity, rate, unit) is read.
Weights are computed here; the Excel weight, total and progress columns are
ignored except as cross-checks. The workbook must have been saved by Excel (or
LibreOffice) so linked rates have cached values.

Replacement rules
  * A contract without a BOQ can be imported.
  * A contract that already has a BOQ can be replaced (the old BOQ is removed
    completely) until the first PhysicalProgress row, or the first IPC line
    that has a quantity, exists. From then on the BOQ is locked for good.
  * Legacy IPC lines (typed amount, no quantity) do not block a replacement.
    They are written to a CSV file first, and their IPCs go back to 'pending'.
"""
import csv
import os
import re
import zipfile
from dataclasses import dataclass, field
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from openpyxl import load_workbook

from .boq_weights import allocate_weights, recompute_weights
from .money import CENT, money

ALLOWED_UNITS = {'m', 'm2', 'm3', 'km', 'kg', 'ton', 'No.', 'Set', 'LS', 'PS', 'Day', 'Month', '%'}
REQUIRED_SHEETS = ('BOQ Summary', 'Detail BoQ', 'Units', 'Checks')
HEADER = {1: 'no.', 2: 'description', 3: 'unit', 4: 'quantity', 5: 'unit rate (etb)', 6: 'total price (etb)'}
BILL_RE = re.compile(r'^Bill No\.\s*(\d+)$', re.I)
SECTION_RE = re.compile(r'^\d+\.\d+$')
ITEM_RE = re.compile(r'^\d+\.\d+\.\d+$')
COL = dict(no=1, desc=2, unit=3, qty=4, rate=5, total=6, ref=13, remarks=14)
SUMMARY_LABELS = {
    'subtotal': ('sub-total of bills', 'sub total of bills', 'subtotal of bills'),
    'contingency': ('physical contingency',),
    'total_excl_vat': ('total excl. vat', 'total excl vat', 'total excluding vat'),
    'vat': ('vat',),
    'grand_total': ('grand total',),
}
VAT_RATE = Decimal('0.15')
TOLERANCE = Decimal('1.00')
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_UNPACKED_BYTES = 50 * 1024 * 1024
ZIP_SIGNATURE = b'PK\x03\x04'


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


def validate_upload(upload):
    """
    Reject anything that is not a plain, reasonably sized .xlsx workbook, with a
    message the user can act on. Raises BOQImportError; leaves the file position at 0.
    """
    name = (getattr(upload, 'name', '') or '').lower()
    if not name.endswith('.xlsx'):
        raise BOQImportError(
            'Only .xlsx files are accepted. Macro-enabled (.xlsm), .xls, .csv and other file types are rejected; '
            'save the filled SSIP BOQ template as an Excel Workbook (.xlsx).')
    size = getattr(upload, 'size', None)
    if not size:
        raise BOQImportError('The file is empty.')
    if size > MAX_FILE_BYTES:
        raise BOQImportError(f'The file is {size / 1024 / 1024:.1f} MB; the limit is 5 MB.')

    damaged = ('The file is not a readable Excel workbook (it is damaged or is not really an .xlsx file). '
               'Open it in Excel, save it again as .xlsx and upload it again.')
    try:
        upload.seek(0)
        if upload.read(4) != ZIP_SIGNATURE:
            raise BOQImportError(damaged)
        upload.seek(0)
        try:
            with zipfile.ZipFile(upload) as archive:
                names = archive.namelist()
                if 'xl/workbook.xml' not in names:
                    raise BOQImportError('The file is not an Excel workbook.')
                if any(n.lower().endswith('vbaproject.bin') for n in names):
                    raise BOQImportError('The workbook contains macros, which are not accepted. '
                                         'Save it as a normal Excel Workbook (.xlsx) without macros.')
                if sum(info.file_size for info in archive.infolist()) > MAX_UNPACKED_BYTES:
                    raise BOQImportError('The workbook is too large when unpacked (limit 50 MB).')
                if archive.testzip() is not None:
                    raise BOQImportError(damaged)
        except (zipfile.BadZipFile, OSError, EOFError, ValueError, RuntimeError, NotImplementedError):
            raise BOQImportError(damaged)
    finally:
        upload.seek(0)


def _dec(v):
    if v is None or v == '' or isinstance(v, bool):
        return None
    try:
        return Decimal(str(v))
    except Exception:
        return None


def _text(v):
    return '' if v is None else str(v).strip()


def not_template(res, detail):
    res.err(0, f'This is not the SSIP BOQ template. {detail} '
               'Enter the BOQ in SSIP_BOQ_Template.xlsx and upload that file.', sheet='-')
    return res


def parse_boq_workbook(file) -> ParseResult:
    res = ParseResult()
    try:
        wb = load_workbook(file, data_only=True)
    except Exception as exc:
        res.err(0, f'Cannot open the file as an .xlsx workbook: {exc}', sheet='-')
        return res

    missing = [name for name in REQUIRED_SHEETS if name not in wb.sheetnames]
    if missing:
        return not_template(res, 'Missing sheet(s): ' + ', '.join(missing) + '.')
    ws = wb['Detail BoQ']

    def header_matches(row):
        return all(_text(ws.cell(row, col).value).lower() == title for col, title in HEADER.items())

    header = next((r for r in range(1, 16) if header_matches(r)), None)
    if header is None:
        return not_template(
            res, "The header row of sheet 'Detail BoQ' (No., Description, Unit, Quantity, "
                 "Unit Rate (ETB), Total Price (ETB)) was not found.")

    section_codes, bill_codes, seen = set(), set(), set()
    order = 0
    for r in range(header + 1, ws.max_row + 1):
        raw_no = ws.cell(r, COL['no']).value
        desc = _text(ws.cell(r, COL['desc']).value)
        if isinstance(raw_no, (int, float)) and not isinstance(raw_no, bool):
            res.err(r, f'Item number {raw_no!r} is a number, not text. '
                       'Format column A as Text and retype it (e.g. 1.10).')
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
                res.err(r, f'Section {no} appears before its Bill.')
            section_codes.add(no)
            res.sections.append(ParsedSection(no, desc, parent, order))
            continue
        if not ITEM_RE.match(no):
            res.err(r, f"Unrecognised number '{no}'. Expected 'Bill No. 1', '1.1' or '1.1.1'.")
            continue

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
        amount = money(qty * rate)
        stated = _dec(ws.cell(r, COL['total']).value)
        if stated is not None and abs(stated - amount) > CENT:
            res.err(r, f'{no}: Total Price {stated} differs from quantity x rate = {amount}.')
            continue
        if rate != money(rate):
            res.warn(r, f'{no}: rate has more than 2 decimals and will be rounded.')
        order += 1
        res.items.append(ParsedItem(
            item_no=no, section_code=sec, description=desc, unit=unit,
            quantity=qty.quantize(Decimal('0.0001')), unit_rate=money(rate), amount=amount,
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

    used = {i.section_code for i in res.items}
    for s in res.sections:
        if s.parent_code and s.code not in used:
            res.warn(0, f'Section {s.code} "{s.title}" has no priced items.')

    for item, weight in zip(res.items, allocate_weights([i.amount for i in res.items])):
        item.weight_pct = weight
    res.totals['bills_total'] = sum((i.amount for i in res.items), Decimal('0'))
    _check_summary(wb['BOQ Summary'], res)
    return res


def _read_summary(ws):
    """Find the summary rows by their label (column A or B); the amount is in column C."""
    found = {}
    for r in range(1, ws.max_row + 1):
        label = next((str(ws.cell(r, c).value).strip().lower()
                      for c in (1, 2) if isinstance(ws.cell(r, c).value, str) and ws.cell(r, c).value.strip()), '')
        if not label:
            continue
        for key, prefixes in SUMMARY_LABELS.items():
            if key not in found and label.startswith(prefixes):
                found[key] = (r, _dec(ws.cell(r, 3).value))
    return found


def _check_summary(ws, res):
    """The summary must exist and its sub-total must equal the imported lines; otherwise it is an error."""
    sheet = 'BOQ Summary'
    found = _read_summary(ws)
    if 'subtotal' not in found:
        res.err(0, "The 'Sub-total of Bills' row was not found on the BOQ Summary sheet.", sheet=sheet)
        return
    row, sub = found['subtotal']
    total = res.totals['bills_total']
    if sub is None:
        res.err(row, 'The BOQ Summary sub-total has no value. Open the file in Excel, let it recalculate, '
                     'save, and upload again.', sheet=sheet)
        return
    if abs(sub - total) > CENT:
        res.err(row, f'BOQ Summary sub-total {sub} differs from the sum of the imported lines {total}. '
                     'Open the file in Excel, let it recalculate, save, and upload again.', sheet=sheet)
        return
    for key in ('contingency', 'total_excl_vat', 'vat', 'grand_total'):
        if key in found and found[key][1] is not None:
            res.totals[key] = found[key][1]


def compare_with_contract(result, contract_amount):
    """
    Compare the BOQ with Contract.contract_amount (without VAT). A match with the
    BOQ total excluding or including VAT is accepted.
    """
    amount = money(contract_amount)
    bills = result.totals['bills_total']
    excl_candidates = [bills]
    if 'total_excl_vat' in result.totals:
        excl_candidates.append(result.totals['total_excl_vat'])
    excl = result.totals.get('total_excl_vat', bills)
    incl = result.totals.get('grand_total') or money(excl * (1 + VAT_RATE))

    if any(abs(c - amount) <= TOLERANCE for c in excl_candidates):
        matches = 'excl_vat'
    elif abs(incl - amount) <= TOLERANCE:
        matches = 'incl_vat'
    else:
        matches = 'none'
    return {
        'contract_amount': amount,
        'boq_total_excl_vat': excl,
        'boq_total_incl_vat': incl,
        'matches': matches,
        'difference_vs_excl_vat': amount - excl,
    }


def build_preview(result, contract):
    """Sections, items, total and the comparison with the contract amount, for the confirmation screen."""
    bills = []
    for bill in (s for s in result.sections if s.parent_code is None):
        sections = [s for s in result.sections if s.parent_code == bill.code]
        codes = {s.code for s in sections}
        items = [i for i in result.items if i.section_code in codes]
        bills.append({
            'code': bill.code, 'title': bill.title, 'sections': len(sections),
            'items': len(items), 'amount': sum((i.amount for i in items), Decimal('0')),
        })
    preview = {
        'bills': bills,
        'section_count': sum(1 for s in result.sections if s.parent_code),
        'item_count': len(result.items),
        'boq_total': result.totals.get('bills_total'),
        'comparison': compare_with_contract(result, contract.contract_amount) if result.ok else None,
        'replacement': replacement_status(contract),
    }
    return preview


def replacement_status(contract):
    """What happens to an existing BOQ if a new file is imported, and whether that is still allowed."""
    from contracts.models import BOQItem, IPCLineItem, PhysicalProgress

    items = BOQItem.objects.filter(contract=contract)
    lines = IPCLineItem.objects.filter(boq_item__contract=contract)
    status = {
        'has_boq': items.exists(),
        'existing_items': items.count(),
        'physical_progress_rows': PhysicalProgress.objects.filter(boq_item__contract=contract).count(),
        'quantity_lines': lines.filter(quantity_this_period__isnull=False).count(),
        'legacy_lines': lines.filter(quantity_this_period__isnull=True).count(),
        'blocked': False,
        'reason': '',
    }
    if status['physical_progress_rows'] or status['quantity_lines']:
        status['blocked'] = True
        parts = []
        if status['physical_progress_rows']:
            parts.append(f"{status['physical_progress_rows']} physical progress record(s)")
        if status['quantity_lines']:
            parts.append(f"{status['quantity_lines']} IPC BOQ breakdown line(s) with a quantity")
        status['reason'] = ('The BOQ can no longer be replaced because it already has '
                            + ' and '.join(parts) + '. Use a variation order for changes.')
    return status


def _safe_name(text):
    return re.sub(r'[^A-Za-z0-9._-]+', '_', text)


def export_legacy_lines(contract, lines):
    """Write legacy IPC lines (contract, IPC, item, amount) to a CSV file and return its path."""
    folder = os.path.join(settings.PRIVATE_FILES_ROOT, 'boq_import_backups')
    os.makedirs(folder, exist_ok=True)
    stamp = timezone.now().strftime('%Y%m%d_%H%M%S')
    path = os.path.join(folder, f'legacy_ipc_lines_{_safe_name(contract.contract_number)}_{stamp}.csv')
    with open(path, 'w', newline='', encoding='utf-8-sig') as handle:
        writer = csv.writer(handle)
        writer.writerow(['contract', 'IPC', 'item', 'amount', 'item_description', 'remarks'])
        for line in lines.select_related('ipc', 'boq_item').order_by('ipc__sequence', 'boq_item__sort_order'):
            writer.writerow([contract.contract_number, line.ipc.ipc_number, line.boq_item.item_no,
                             f'{line.certified_amount_etb:.2f}', line.boq_item.description, line.remarks])
    return path


@dataclass
class ImportOutcome:
    log: object
    sections: int
    items: int
    replaced: bool
    legacy_csv_path: str | None
    legacy_lines_removed: int


def import_boq(contract, result: ParseResult, *, user=None, file_name='', replace=False):
    """Write a validated ParseResult into BOQSection / BOQItem in one transaction."""
    from contracts.models import (
        BOQImportLog, BOQItem, BOQSection, BOQStatus, Contract, IPC, IPCLineItem,
    )

    if not result.ok:
        raise BOQImportError('The BOQ has validation errors; nothing was imported.')

    with transaction.atomic():
        contract = Contract.objects.select_for_update().get(pk=contract.pk)
        status = replacement_status(contract)
        replacing = status['has_boq']
        if replacing and not replace:
            raise BOQImportError('This contract already has a BOQ. Confirm the replacement to import a new one.')
        if replacing and status['blocked']:
            raise BOQImportError(status['reason'])

        csv_path, removed = None, 0
        if replacing:
            legacy = IPCLineItem.objects.filter(boq_item__contract=contract, quantity_this_period__isnull=True)
            removed = legacy.count()
            if removed:
                csv_path = export_legacy_lines(contract, legacy)
            # queryset deletes: no per-row delete(), so weights are not recomputed per item
            BOQItem.objects.filter(contract=contract).delete()
            BOQSection.objects.filter(contract=contract).delete()
            IPC.objects.filter(contract=contract).update(boq_status=BOQStatus.PENDING, boq_difference=None)

        by_code = {}
        sections = []
        for s in sorted(result.sections, key=lambda s: s.order):
            section = BOQSection(contract=contract, code=s.code, title=s.title[:255],
                                 parent_section=by_code.get(s.parent_code), sort_order=s.order)
            by_code[s.code] = section
            sections.append(section)
        BOQSection.objects.bulk_create(sections)
        BOQItem.objects.bulk_create([
            BOQItem(contract=contract, section=by_code[i.section_code], item_no=i.item_no,
                    description=i.description, unit=i.unit, quantity=i.quantity,
                    unit_rate_etb=i.unit_rate, total_price_etb=i.amount,
                    weight_pct=i.weight_pct, sort_order=i.order)
            for i in result.items
        ])
        recompute_weights(contract.pk)          # once per import, never per row

        contract.boq_locked_at = timezone.now()
        contract.save(update_fields=['boq_locked_at'])
        log = BOQImportLog.objects.create(
            contract=contract, file_name=file_name[:255], imported_by=user,
            boq_total=result.totals['bills_total'],
            section_count=len(sections), item_count=len(result.items),
            replaced_existing=replacing,
        )
    return ImportOutcome(log=log, sections=len(sections), items=len(result.items), replaced=replacing,
                         legacy_csv_path=csv_path, legacy_lines_removed=removed)
