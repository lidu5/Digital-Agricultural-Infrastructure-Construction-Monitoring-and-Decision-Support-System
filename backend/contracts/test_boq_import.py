import csv
import os
import tempfile
import zipfile
from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from unittest import skipUnless
from unittest.mock import patch

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import SimpleTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from openpyxl import Workbook
from rest_framework.test import APIClient

from contracts.factories import make_contract, make_ipc, make_project, make_user
from contracts.models import (
    BOQImportLog, BOQItem, BOQSection, IPC, IPCLineItem, PhysicalProgress,
)
from contracts.services import boq_import
from contracts.services.boq_import import (
    BOQImportError, build_preview, compare_with_contract, import_boq,
    parse_boq_workbook, replacement_status, validate_upload,
)

D = Decimal
BASE = Path(settings.BASE_DIR)
EXAMPLE = BASE / 'Example_SSIP_BOQ_for_Import (1).xlsx'
CORRECTED = BASE / 'Kushmegel_SSIP_BOQ-Corrected (1).xlsx'

TEST_A = [
    ('1.1.1', 'Mobilization', 'LS', 1, 300000),
    ('1.1.2', 'Soil excavation', 'm3', 1000, 340),
    ('1.1.3', 'Stone masonry', 'm3', 200, 6500),
    ('1.1.4', 'Plastering', 'm2', 1500, 440),
]


def build_workbook(items=TEST_A, subtotal='auto', sheets=True, header=True, extra_rows=()):
    """
    A minimal SSIP-style workbook. items: (no, description, unit, qty, rate[, stated_total]).
    subtotal: 'auto' (sum of lines), a number, or None (no sub-total row).
    """
    wb = Workbook()
    summary = wb.active
    summary.title = 'BOQ Summary'
    detail = wb.create_sheet('Detail BoQ')
    if sheets:
        wb.create_sheet('Units')
        wb.create_sheet('Checks')
    if header:
        for col, title in enumerate(['No.', 'Description', 'Unit', 'Quantity', 'Unit Rate (ETB)',
                                     'Total Price (ETB)'], start=1):
            detail.cell(4, col, title)
    detail.cell(5, 1, 'Bill No. 1')
    detail.cell(5, 2, 'GENERAL WORKS')
    detail.cell(6, 1, '1.1')
    detail.cell(6, 2, 'Works')
    row = 7
    total = D('0')
    for item in list(items) + list(extra_rows):
        no, desc, unit, qty, rate = item[:5]
        detail.cell(row, 1, no)
        detail.cell(row, 2, desc)
        detail.cell(row, 3, unit)
        detail.cell(row, 4, qty)
        detail.cell(row, 5, rate)
        stated = item[5] if len(item) > 5 else (D(str(qty)) * D(str(rate)) if qty and rate else None)
        detail.cell(row, 6, float(stated) if stated is not None else None)
        if qty and rate:
            total += D(str(qty)) * D(str(rate))
        row += 1
    summary.cell(8, 1, 'No.')
    summary.cell(8, 2, 'Bill')
    summary.cell(8, 3, 'Amount (ETB)')
    if subtotal is not None:
        summary.cell(9, 2, 'Sub-total of Bills')
        summary.cell(9, 3, float(total if subtotal == 'auto' else subtotal))
        summary.cell(10, 2, 'Total excl. VAT')
        summary.cell(10, 3, float(total))
        summary.cell(11, 2, 'VAT (15%)')
        summary.cell(11, 3, float(total * D('0.15')))
        summary.cell(12, 2, 'GRAND TOTAL (ETB)')
        summary.cell(12, 3, float(total * D('1.15')))
    buffer = BytesIO()
    wb.save(buffer)
    buffer.seek(0)
    return buffer


def messages(result):
    return ' | '.join(m for _, _, m in result.errors)


class ParserRuleTests(SimpleTestCase):
    def test_test_a_boq_parses_with_expected_weights(self):
        result = parse_boq_workbook(build_workbook())
        self.assertTrue(result.ok, result.errors)
        self.assertEqual(result.totals['bills_total'], D('2600000.00'))
        self.assertEqual([i.weight_pct for i in result.items],
                         [D('11.5385'), D('13.0769'), D('50.0000'), D('25.3846')])
        self.assertEqual(sum(i.weight_pct for i in result.items), D('100'))
        self.assertEqual([s.code for s in result.sections], ['1', '1.1'])
        self.assertEqual(result.sections[1].parent_code, '1')

    def test_missing_rate_is_rejected_with_row(self):
        result = parse_boq_workbook(build_workbook(extra_rows=[('1.1.5', 'No rate', 'm', 10, None)]))
        self.assertFalse(result.ok)
        sheet, row, message = result.errors[0]
        self.assertEqual((sheet, row), ('Detail BoQ', 11))
        self.assertIn('rate', message)

    def test_missing_unit_and_unknown_unit_are_rejected(self):
        result = parse_boq_workbook(build_workbook(extra_rows=[
            ('1.1.5', 'No unit', None, 1, 10), ('1.1.6', 'Pieces', 'Pcs', 1, 10)]))
        self.assertIn('unit is missing', messages(result))
        self.assertIn("unit 'Pcs' is not in the allowed list", messages(result))

    def test_placeholders_and_dots_are_rejected(self):
        result = parse_boq_workbook(build_workbook(extra_rows=[
            ('1.1.5', 'Concrete [grade]', 'm3', 1, 10), ('1.1.6', 'Unfinished...', 'm3', 1, 10)]))
        self.assertEqual(messages(result).count('placeholder'), 2)

    def test_ls_and_ps_lines_must_have_quantity_one(self):
        result = parse_boq_workbook(build_workbook(extra_rows=[
            ('1.1.5', 'Lump sum', 'LS', 2, 100), ('1.1.6', 'Provisional', 'PS', 3, 100)]))
        self.assertIn('LS lines must have quantity 1', messages(result))
        self.assertIn('PS lines must have quantity 1', messages(result))

    def test_duplicate_item_numbers_are_rejected(self):
        result = parse_boq_workbook(build_workbook(extra_rows=[('1.1.1', 'Again', 'm', 1, 10)]))
        self.assertIn('duplicate item number', messages(result))

    def test_item_number_stored_as_number_is_rejected(self):
        result = parse_boq_workbook(build_workbook(extra_rows=[(1.11, 'Typed as number', 'm', 1, 10)]))
        self.assertIn('is a number, not text', messages(result))

    def test_total_price_must_equal_quantity_times_rate(self):
        result = parse_boq_workbook(build_workbook(extra_rows=[('1.1.5', 'Wrong total', 'm', 10, 5, 55)]))
        self.assertIn('Total Price 55', messages(result))
        self.assertIn('quantity x rate = 50.00', messages(result))

    def test_summary_total_must_equal_imported_lines(self):
        result = parse_boq_workbook(build_workbook(subtotal=2599000))
        self.assertFalse(result.ok)
        sheet, _, message = result.errors[0]
        self.assertEqual(sheet, 'BOQ Summary')
        self.assertIn('differs from the sum of the imported lines', message)

    def test_missing_summary_row_is_an_error_not_skipped(self):
        result = parse_boq_workbook(build_workbook(subtotal=None))
        self.assertFalse(result.ok)
        self.assertIn("'Sub-total of Bills' row was not found", messages(result))

    def test_description_without_quantity_is_skipped_with_warning(self):
        result = parse_boq_workbook(build_workbook(extra_rows=[('1.1.5', 'Not yet measured', 'm', None, 10)]))
        self.assertTrue(result.ok, result.errors)
        self.assertEqual(len(result.items), 4)
        self.assertTrue(any('no quantity' in m for _, _, m in result.warnings))

    def test_other_workbooks_are_plainly_not_the_template(self):
        result = parse_boq_workbook(build_workbook(sheets=False))
        self.assertFalse(result.ok)
        self.assertIn('This is not the SSIP BOQ template', messages(result))
        self.assertIn('Units, Checks', messages(result))

        result = parse_boq_workbook(build_workbook(header=False))
        self.assertIn('This is not the SSIP BOQ template', messages(result))
        self.assertIn('header row', messages(result))

    def test_file_that_is_not_a_workbook_is_rejected(self):
        result = parse_boq_workbook(BytesIO(b'not an excel file'))
        self.assertIn('Cannot open the file', messages(result))


class ContractComparisonTests(SimpleTestCase):
    def setUp(self):
        self.result = parse_boq_workbook(build_workbook())

    def test_matches_excluding_or_including_vat(self):
        self.assertEqual(compare_with_contract(self.result, D('2600000.00'))['matches'], 'excl_vat')
        self.assertEqual(compare_with_contract(self.result, D('2990000.00'))['matches'], 'incl_vat')
        self.assertEqual(compare_with_contract(self.result, D('2600000.50'))['matches'], 'excl_vat')

    def test_no_match_reports_difference(self):
        comparison = compare_with_contract(self.result, D('10000000'))
        self.assertEqual(comparison['matches'], 'none')
        self.assertEqual(comparison['difference_vs_excl_vat'], D('7400000.00'))


@skipUnless(EXAMPLE.exists(), 'example workbook not in backend/')
class RealWorkbookTests(SimpleTestCase):
    def test_kushmegel_example_in_template_format_imports_cleanly(self):
        result = parse_boq_workbook(str(EXAMPLE))
        self.assertTrue(result.ok, result.errors)
        self.assertEqual(len(result.items), 125)
        self.assertEqual(result.totals['bills_total'], D('118904235.46'))
        self.assertEqual(sum(i.weight_pct for i in result.items), D('100'))
        self.assertEqual(compare_with_contract(result, D('118904235.46'))['matches'], 'excl_vat')
        self.assertEqual(compare_with_contract(result, D('136739870.78'))['matches'], 'incl_vat')

    @skipUnless(CORRECTED.exists(), 'corrected workbook not in backend/')
    def test_corrected_workbook_is_rejected_as_not_the_template(self):
        result = parse_boq_workbook(str(CORRECTED))
        self.assertFalse(result.ok)
        self.assertEqual(len(result.errors), 1)
        self.assertIn('This is not the SSIP BOQ template', messages(result))


def zip_bytes(files):
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


class UploadValidationTests(SimpleTestCase):
    def check(self, content, name='boq.xlsx'):
        upload = SimpleUploadedFile(name, content)
        validate_upload(upload)
        return upload

    def assertRejected(self, content, expected, name='boq.xlsx'):
        with self.assertRaises(BOQImportError) as caught:
            self.check(content, name)
        self.assertIn(expected, str(caught.exception))

    def test_a_normal_workbook_is_accepted_and_left_readable(self):
        upload = self.check(build_workbook().getvalue())
        self.assertEqual(upload.tell(), 0)
        self.assertTrue(parse_boq_workbook(upload).ok)

    def test_only_xlsx_is_accepted(self):
        valid = build_workbook().getvalue()
        for name in ('boq.xlsm', 'boq.xls', 'boq.csv', 'boq.xlsx.exe', 'boq', 'boq.XLSM'):
            with self.subTest(name=name):
                self.assertRejected(valid, 'Only .xlsx files are accepted', name=name)
        self.check(valid, name='BOQ.XLSX')

    def test_empty_file_is_rejected(self):
        self.assertRejected(b'', 'The file is empty')

    def test_files_over_5_mb_are_rejected(self):
        self.assertRejected(b'PK\x03\x04' + b'0' * (5 * 1024 * 1024), 'the limit is 5 MB')

    def test_text_renamed_to_xlsx_is_rejected(self):
        self.assertRejected(b'name,qty\nmobilization,1\n', 'not a readable Excel workbook')

    def test_truncated_workbook_is_rejected(self):
        valid = build_workbook().getvalue()
        self.assertRejected(valid[:len(valid) // 2], 'not a readable Excel workbook')

    def test_zip_that_is_not_a_workbook_is_rejected(self):
        self.assertRejected(zip_bytes({'notes.txt': 'hello'}), 'not an Excel workbook')

    def test_workbook_with_macros_is_rejected_even_if_named_xlsx(self):
        content = zip_bytes({'xl/workbook.xml': '<workbook/>', 'xl/vbaProject.bin': b'macro'})
        self.assertRejected(content, 'contains macros')

    def test_zip_bomb_is_rejected(self):
        content = zip_bytes({'xl/workbook.xml': b'0' * (51 * 1024 * 1024)})
        self.assertLess(len(content), 5 * 1024 * 1024)
        self.assertRejected(content, 'too large when unpacked')

    def test_workbook_that_opens_but_has_broken_parts_is_reported_by_the_parser(self):
        content = zip_bytes({'xl/workbook.xml': '<not-xml', '[Content_Types].xml': '<Types/>'})
        self.check(content)
        result = parse_boq_workbook(SimpleUploadedFile('boq.xlsx', content))
        self.assertFalse(result.ok)
        self.assertIn('Cannot open the file', messages(result))


class PrivateStorageTests(SimpleTestCase):
    def test_legacy_csv_folder_is_outside_media_and_static_roots(self):
        private = os.path.abspath(settings.PRIVATE_FILES_ROOT)
        for public in (settings.MEDIA_ROOT, getattr(settings, 'STATIC_ROOT', None)):
            if public:
                public = os.path.abspath(public)
                self.assertNotEqual(os.path.commonpath([private, public]), public,
                                    f'{private} must not be inside {public}')

    def test_private_and_media_folders_are_git_ignored(self):
        lines = [line.strip() for line in (BASE / '.gitignore').read_text().splitlines()]
        self.assertIn('private/', lines)
        self.assertIn('media/', lines)


class ImportServiceTests(TestCase):
    def setUp(self):
        self.contract = make_contract('2600000.00')
        self.user = make_user()
        self.media = tempfile.TemporaryDirectory()
        self.addCleanup(self.media.cleanup)
        patcher = override_settings(PRIVATE_FILES_ROOT=self.media.name)
        patcher.enable()
        self.addCleanup(patcher.disable)

    def parsed(self, **kwargs):
        return parse_boq_workbook(build_workbook(**kwargs))

    def do_import(self, replace=False, **kwargs):
        return import_boq(self.contract, self.parsed(**kwargs), user=self.user,
                          file_name='boq.xlsx', replace=replace)

    def test_import_creates_structure_weights_lock_and_log(self):
        outcome = self.do_import()
        self.assertEqual((outcome.sections, outcome.items, outcome.replaced), (2, 4, False))
        bill = BOQSection.objects.get(contract=self.contract, code='1')
        section = BOQSection.objects.get(contract=self.contract, code='1.1')
        self.assertIsNone(bill.parent_section)
        self.assertEqual(section.parent_section, bill)
        items = list(BOQItem.objects.filter(contract=self.contract))
        self.assertEqual([i.item_no for i in items], ['1.1.1', '1.1.2', '1.1.3', '1.1.4'])
        self.assertEqual(sum(i.weight_pct for i in items), D('100'))
        self.assertEqual(items[2].weight_pct, D('50.0000'))
        self.contract.refresh_from_db()
        self.assertIsNotNone(self.contract.boq_locked_at)
        log = BOQImportLog.objects.get(contract=self.contract)
        self.assertEqual((log.file_name, log.imported_by, log.boq_total, log.item_count, log.replaced_existing),
                         ('boq.xlsx', self.user, D('2600000.00'), 4, False))

    def test_invalid_result_imports_nothing(self):
        bad = self.parsed(extra_rows=[('1.1.5', 'No rate', 'm', 10, None)])
        with self.assertRaises(BOQImportError):
            import_boq(self.contract, bad, user=self.user, file_name='x.xlsx')
        self.assertFalse(BOQItem.objects.filter(contract=self.contract).exists())

    def test_existing_boq_needs_explicit_replace(self):
        self.do_import()
        with self.assertRaisesMessage(BOQImportError, 'already has a BOQ'):
            self.do_import()

    def test_replacement_removes_the_old_boq_completely(self):
        self.do_import()
        outcome = self.do_import(replace=True, items=TEST_A[:2])
        self.assertTrue(outcome.replaced)
        self.assertEqual(list(BOQItem.objects.filter(contract=self.contract).values_list('item_no', flat=True)),
                         ['1.1.1', '1.1.2'])
        self.assertEqual(BOQSection.objects.filter(contract=self.contract).count(), 2)
        self.assertEqual(BOQImportLog.objects.filter(contract=self.contract).count(), 2)
        self.assertTrue(BOQImportLog.objects.filter(contract=self.contract, replaced_existing=True).exists())
        self.assertEqual(sum(BOQItem.objects.filter(contract=self.contract).values_list('weight_pct', flat=True)),
                         D('100'))

    def test_physical_progress_blocks_replacement(self):
        self.do_import()
        item = BOQItem.objects.get(contract=self.contract, item_no='1.1.3')
        PhysicalProgress.objects.create(boq_item=item, record_date=date(2026, 3, 1),
                                        actual_qty_completed=D('10'), recorded_by=self.user,
                                        approved_date=date(2026, 3, 1))
        self.assertTrue(replacement_status(self.contract)['blocked'])
        with self.assertRaisesMessage(BOQImportError, 'physical progress'):
            self.do_import(replace=True)
        self.assertEqual(BOQItem.objects.filter(contract=self.contract).count(), 4)

    def test_ipc_line_with_quantity_blocks_replacement(self):
        self.do_import()
        item = BOQItem.objects.get(contract=self.contract, item_no='1.1.3')
        IPCLineItem.objects.create(ipc=make_ipc(self.contract, 'IPC1', '260000'), boq_item=item,
                                   quantity_this_period=D('40'))
        with self.assertRaisesMessage(BOQImportError, 'with a quantity'):
            self.do_import(replace=True)

    def test_legacy_lines_do_not_block_and_are_exported_before_removal(self):
        self.do_import()
        item = BOQItem.objects.get(contract=self.contract, item_no='1.1.3')
        other = BOQItem.objects.get(contract=self.contract, item_no='1.1.2')
        ipc = make_ipc(self.contract, 'IPC1', '300000')
        IPCLineItem.objects.create(ipc=ipc, boq_item=item, certified_amount_etb=D('123456.78'), remarks='first')
        IPCLineItem.objects.create(ipc=ipc, boq_item=other, certified_amount_etb=D('1000.00'))
        IPC.objects.filter(pk=ipc.pk).update(boq_status='complete', boq_difference=D('5.00'))

        status = replacement_status(self.contract)
        self.assertFalse(status['blocked'])
        self.assertEqual(status['legacy_lines'], 2)

        outcome = self.do_import(replace=True)

        self.assertEqual(outcome.legacy_lines_removed, 2)
        self.assertTrue(os.path.isfile(outcome.legacy_csv_path))
        self.assertTrue(outcome.legacy_csv_path.startswith(self.media.name))
        self.assertFalse(os.path.abspath(outcome.legacy_csv_path).startswith(os.path.abspath(settings.MEDIA_ROOT)))
        with open(outcome.legacy_csv_path, newline='', encoding='utf-8-sig') as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual({(r['contract'], r['IPC'], r['item'], r['amount']) for r in rows},
                         {(self.contract.contract_number, 'IPC1', '1.1.3', '123456.78'),
                          (self.contract.contract_number, 'IPC1', '1.1.2', '1000.00')})
        self.assertFalse(IPCLineItem.objects.filter(ipc=ipc).exists())
        ipc.refresh_from_db()
        self.assertEqual(ipc.boq_status, 'pending')
        self.assertIsNone(ipc.boq_difference)

    def test_no_csv_when_there_are_no_legacy_lines(self):
        self.do_import()
        outcome = self.do_import(replace=True)
        self.assertIsNone(outcome.legacy_csv_path)
        self.assertFalse(os.path.exists(os.path.join(self.media.name, 'boq_import_backups')))

    def test_weights_are_recomputed_once_per_import(self):
        with patch('contracts.services.boq_import.recompute_weights') as recompute:
            self.do_import()
        recompute.assert_called_once_with(self.contract.pk)

    def test_query_count_does_not_grow_with_the_number_of_lines(self):
        many = [(f'1.1.{n}', f'Line {n}', 'm', 10, 5) for n in range(1, 151)]
        with CaptureQueriesContext(connection) as small:
            self.do_import(items=TEST_A)
        BOQItem.objects.filter(contract=self.contract).delete()
        BOQSection.objects.filter(contract=self.contract).delete()
        with CaptureQueriesContext(connection) as large:
            self.do_import(items=many)
        self.assertEqual(len(small), len(large))
        self.assertEqual(sum(BOQItem.objects.filter(contract=self.contract).values_list('weight_pct', flat=True)),
                         D('100'))

    def test_preview_has_bills_totals_and_replacement_info(self):
        result = self.parsed()
        preview = build_preview(result, self.contract)
        self.assertEqual(preview['item_count'], 4)
        self.assertEqual(preview['boq_total'], D('2600000.00'))
        self.assertEqual(preview['comparison']['matches'], 'excl_vat')
        self.assertEqual(preview['bills'][0]['items'], 4)
        self.assertFalse(preview['replacement']['has_boq'])


class ImportApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.project = make_project()
        cls.contract = make_contract('2600000.00', project=cls.project)
        cls.admin = make_user('admin')
        cls.viewer = make_user('national_viewer')
        cls.other_manager = make_user('regional_manager', region=make_project().region)
        cls.own_manager = make_user('regional_manager', region=cls.project.region)

    def setUp(self):
        self.media = tempfile.TemporaryDirectory()
        self.addCleanup(self.media.cleanup)
        patcher = override_settings(PRIVATE_FILES_ROOT=self.media.name)
        patcher.enable()
        self.addCleanup(patcher.disable)
        self.client = APIClient()

    def url(self, action):
        return f'/api/contracts/contracts/{self.contract.pk}/boq-import/{action}/'

    def upload(self, buffer=None, name='boq.xlsx', **extra):
        buffer = buffer or build_workbook()
        return {'file': SimpleUploadedFile(name, buffer.read(),
                content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'), **extra}

    def test_preview_saves_nothing_and_confirm_imports(self):
        self.client.force_authenticate(self.admin)
        response = self.client.post(self.url('preview'), self.upload(), format='multipart')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['ok'])
        self.assertEqual(response.data['preview']['boq_total'], '2600000.00')
        self.assertEqual(response.data['preview']['comparison']['matches'], 'excl_vat')
        self.assertFalse(BOQItem.objects.filter(contract=self.contract).exists())

        response = self.client.post(self.url('confirm'), self.upload(), format='multipart')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['items'], 4)
        self.assertEqual(BOQItem.objects.filter(contract=self.contract).count(), 4)
        from audit.models import AuditLog
        entry = AuditLog.objects.get(object_id=str(response.data['log_id']))
        self.assertEqual(entry.actor, self.admin)
        self.assertEqual(entry.changed_fields['file_name'], 'boq.xlsx')

    def test_validation_errors_are_listed_by_sheet_row_and_message(self):
        self.client.force_authenticate(self.admin)
        buffer = build_workbook(extra_rows=[('1.1.5', 'No rate', 'm', 10, None)])
        response = self.client.post(self.url('confirm'), self.upload(buffer), format='multipart')
        self.assertEqual(response.status_code, 400)
        error = response.data['errors'][0]
        self.assertEqual((error['sheet'], error['row']), ('Detail BoQ', 11))
        self.assertIn('rate', error['message'])
        self.assertFalse(BOQItem.objects.filter(contract=self.contract).exists())

    def test_wrong_file_is_called_not_the_template(self):
        self.client.force_authenticate(self.admin)
        response = self.client.post(self.url('preview'), self.upload(build_workbook(sheets=False)),
                                    format='multipart')
        self.assertFalse(response.data['ok'])
        self.assertIn('This is not the SSIP BOQ template', response.data['errors'][0]['message'])

    def test_missing_file_is_rejected(self):
        self.client.force_authenticate(self.admin)
        for action in ('preview', 'confirm'):
            response = self.client.post(self.url(action), {}, format='multipart')
            self.assertEqual(response.status_code, 400)
            self.assertIn('Choose the filled SSIP BOQ template', response.data['detail'])

    def test_bad_uploads_get_a_clear_400_never_a_500(self):
        self.client.force_authenticate(self.admin)
        valid = build_workbook().getvalue()
        cases = [
            ('xlsm', 'boq.xlsm', valid, 'Only .xlsx files are accepted'),
            ('xls', 'boq.xls', valid, 'Only .xlsx files are accepted'),
            ('csv', 'boq.csv', b'a,b\n1,2\n', 'Only .xlsx files are accepted'),
            ('empty', 'boq.xlsx', b'', 'The file is empty'),
            ('oversize', 'boq.xlsx', b'PK\x03\x04' + b'0' * (5 * 1024 * 1024), 'the limit is 5 MB'),
            ('text', 'boq.xlsx', b'not an excel file', 'not a readable Excel workbook'),
            ('truncated', 'boq.xlsx', valid[:len(valid) // 2], 'not a readable Excel workbook'),
            ('macros', 'boq.xlsx',
             zip_bytes({'xl/workbook.xml': '<workbook/>', 'xl/vbaProject.bin': b'x'}), 'contains macros'),
        ]
        for label, name, content, expected in cases:
            for action in ('preview', 'confirm'):
                with self.subTest(case=label, action=action):
                    response = self.client.post(
                        self.url(action), {'file': SimpleUploadedFile(name, content)}, format='multipart')
                    self.assertEqual(response.status_code, 400)
                    self.assertIn(expected, response.data['detail'])
        self.assertFalse(BOQItem.objects.filter(contract=self.contract).exists())

    def test_unexpected_parser_failure_is_a_400_not_a_500(self):
        self.client.force_authenticate(self.admin)
        with patch('contracts.services.boq_import.parse_boq_workbook', side_effect=RuntimeError('boom')):
            with self.assertLogs('contracts.views', level='ERROR'):
                response = self.client.post(self.url('preview'), self.upload(), format='multipart')
        self.assertEqual(response.status_code, 400)
        self.assertIn('could not be read as the SSIP BOQ template', response.data['detail'])

    def test_replacement_needs_replace_flag_and_reports_legacy_csv(self):
        self.client.force_authenticate(self.admin)
        self.client.post(self.url('confirm'), self.upload(), format='multipart')
        response = self.client.post(self.url('confirm'), self.upload(), format='multipart')
        self.assertEqual(response.status_code, 409)

        item = BOQItem.objects.get(contract=self.contract, item_no='1.1.3')
        IPCLineItem.objects.create(ipc=make_ipc(self.contract, 'IPC1', '1'), boq_item=item,
                                   certified_amount_etb=D('500.00'))
        response = self.client.post(self.url('confirm'), self.upload(replace='true'), format='multipart')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(response.data['replaced_existing'])
        self.assertEqual(response.data['legacy_lines_removed'], 1)
        self.assertTrue(os.path.isfile(response.data['legacy_lines_csv']))

    def test_blocked_replacement_returns_409_with_reason(self):
        self.client.force_authenticate(self.admin)
        self.client.post(self.url('confirm'), self.upload(), format='multipart')
        item = BOQItem.objects.get(contract=self.contract, item_no='1.1.3')
        PhysicalProgress.objects.create(boq_item=item, record_date=date(2026, 3, 1),
                                        actual_qty_completed=D('5'), recorded_by=self.admin,
                                        approved_date=date(2026, 3, 1))
        response = self.client.post(self.url('confirm'), self.upload(replace='true'), format='multipart')
        self.assertEqual(response.status_code, 409)
        self.assertIn('physical progress', response.data['detail'])

    def test_permissions(self):
        self.client.force_authenticate(self.viewer)
        self.assertEqual(self.client.post(self.url('preview'), self.upload(), format='multipart').status_code, 403)
        self.client.force_authenticate(self.other_manager)
        self.assertEqual(self.client.post(self.url('preview'), self.upload(), format='multipart').status_code, 404)
        self.client.force_authenticate(self.own_manager)
        self.assertEqual(self.client.post(self.url('preview'), self.upload(), format='multipart').status_code, 200)

    def test_regional_manager_from_another_region_is_denied_on_both_endpoints(self):
        # Region-scoped queryset: the contract is invisible to a manager from
        # another region, so both import endpoints return 404 (not 403 — the
        # object's existence is not leaked to them).
        self.client.force_authenticate(self.other_manager)
        for action in ('preview', 'confirm'):
            response = self.client.post(self.url(action), self.upload(), format='multipart')
            self.assertEqual(response.status_code, 404, f'{action} should be denied')

    def test_imported_boq_is_locked_against_item_by_item_edits(self):
        self.client.force_authenticate(self.admin)
        self.client.post(self.url('confirm'), self.upload(), format='multipart')
        item = BOQItem.objects.get(contract=self.contract, item_no='1.1.3')
        response = self.client.patch(f'/api/contracts/boq-items/{item.pk}/', {'quantity': '300'}, format='json')
        self.assertEqual(response.status_code, 403)
        self.assertIn('locked', str(response.data['detail']))
        response = self.client.delete(f'/api/contracts/boq-items/{item.pk}/')
        self.assertEqual(response.status_code, 403)
        item.refresh_from_db()
        self.assertEqual(item.quantity, D('200.0000'))

    def test_manual_boq_of_unlocked_contract_can_still_be_edited(self):
        self.client.force_authenticate(self.admin)
        section = BOQSection.objects.create(contract=self.contract, code='1', title='Manual')
        response = self.client.post('/api/contracts/boq-items/', {
            'contract': str(self.contract.pk), 'section': str(section.pk), 'item_no': '1.1.1',
            'description': 'x', 'unit': 'm', 'quantity': '10', 'unit_rate_etb': '5',
            'total_price_etb': '1', 'weight_pct': '99',   # typed values are ignored
        }, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['total_price_etb'], '50.00')
        self.assertEqual(response.data['weight_pct'], '100.0000')
