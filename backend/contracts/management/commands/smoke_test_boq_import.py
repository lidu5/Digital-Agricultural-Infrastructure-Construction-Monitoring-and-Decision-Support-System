"""
End-to-end smoke test of the BOQ import + progress workflow against the dev
database, inside a single transaction that is ALWAYS rolled back — nothing is
left behind (objects, audit logs and the BOQ import are all undone).

Run from backend/:

    C:\\venvs\\dipcmt-dss\\Scripts\\python.exe manage.py smoke_test_boq_import
    C:\\venvs\\dipcmt-dss\\Scripts\\python.exe manage.py smoke_test_boq_import --workbook "Example_SSIP_BOQ_for_Import (1).xlsx"
"""
import os
from decimal import Decimal

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from rest_framework.test import APIClient

EXPECTED_TOTAL = Decimal('118904235.46')


class Command(BaseCommand):
    help = 'Transaction-rolled-back smoke test of BOQ import and progress endpoints.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--workbook',
            default=os.path.join(settings.BASE_DIR, 'Example_SSIP_BOQ_for_Import (1).xlsx'),
            help='Path to the SSIP BOQ .xlsx (default: the example file in backend/).',
        )

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError('smoke_test_boq_import is a development-only command; it refuses to run when DEBUG is off.')
        workbook = options['workbook']
        if not os.path.isfile(workbook):
            raise CommandError(f'Workbook not found: {workbook}')
        if not workbook.lower().endswith('.xlsx'):
            raise CommandError('The workbook must be a .xlsx file.')

        checks = []

        def report(label, ok, detail=''):
            checks.append(ok)
            self.stdout.write(('PASS' if ok else 'FAIL') + f'  {label}' + (f'  — {detail}' if detail else ''))

        with transaction.atomic():
            try:
                self._run(workbook, report)
            finally:
                transaction.set_rollback(True)

        self.stdout.write('')
        self.stdout.write(f'{sum(checks)}/{len(checks)} checks passed. '
                          'Everything was rolled back — nothing was written to the database.')

    def _run(self, workbook, report):
        from contracts.factories import make_contract, make_project, make_user
        from contracts.models import BOQItem

        user = make_user('admin')
        client = APIClient(HTTP_HOST='localhost')  # 'testserver' is not in ALLOWED_HOSTS
        client.force_authenticate(user)

        # ---- (a) throwaway contract --------------------------------------
        contract = make_contract('118904235.46', number='SMOKE-TEST', project=make_project())
        ok = contract.contract_amount == EXPECTED_TOTAL
        report('a. throwaway contract (SMOKE-TEST, 118,904,235.46 ex-VAT)', ok,
               f'contract_amount={contract.contract_amount}')

        base = f'/api/contracts/contracts/{contract.pk}'
        with open(workbook, 'rb') as handle:
            content = handle.read()
        filename = os.path.basename(workbook)

        def post_upload(action, extra=None):
            payload = {'file': SimpleUploadedFile(filename, content)}
            if extra:
                payload.update(extra)
            return client.post(f'{base}/boq-import/{action}/', payload, format='multipart')

        # ---- (b) preview + confirm ----------------------------------------
        preview = post_upload('preview')
        preview_data = getattr(preview, 'data', {}) or {}
        ok = preview.status_code == 200 and preview_data.get('ok')
        report('b. preview validates the template', ok,
               f'HTTP {preview.status_code}: {preview_data.get("detail", "")}'.rstrip(': '))
        if not ok:
            for error in preview_data.get('errors', [])[:5]:
                self.stdout.write(f"       {error['sheet']} row {error['row']}: {error['message']}")
            return

        confirm = post_upload('confirm')
        confirm_data = getattr(confirm, 'data', {}) or {}
        ok = confirm.status_code == 201
        if ok:
            data = confirm_data
            contract.refresh_from_db()
            comparison = data.get('comparison', {})
            self.stdout.write(f"       sections={data['sections']}  items={data['items']}  "
                              f"boq_total={data['boq_total']}  contract_match={comparison.get('matches')}")
            self.stdout.write(f"       boq_locked_at={contract.boq_locked_at}")
            ok = (data['sections'] == 23 and data['items'] == 125
                  and Decimal(data['boq_total']) == EXPECTED_TOTAL
                  and comparison.get('matches') == 'excl_vat'
                  and contract.boq_locked_at is not None)
        report('b. confirm imports 23 sections / 125 items, matches contract, locks BOQ',
               ok, f'HTTP {confirm.status_code}' if not ok else '')

        # ---- (c) progress endpoint, zero state ----------------------------
        progress = client.get(f'{base}/boq-progress/')
        progress_data = getattr(progress, 'data', {}) or {}
        physical = progress_data.get('physical_pct') if progress.status_code == 200 else '?'
        ok = progress.status_code == 200 and physical == '0.0000'
        report('c. boq-progress returns 0.0000% before any measurement', ok,
               f'HTTP {progress.status_code}, physical_pct={physical}')

        item = BOQItem.objects.filter(contract=contract, quantity__gt=0).order_by('sort_order').first()
        if item is None:
            report('d/e. found a BOQ line to measure', False, 'no BOQ items')
            return
        self.stdout.write(f'       measuring item {item.item_no} "{item.description[:40]}" '
                          f'(contract qty {item.quantity}, weight {item.weight_pct}%)')

        def post_progress(day, qty):
            return client.post('/api/contracts/physical-progress/', {
                'boq_item': str(item.pk),
                'record_date': f'2026-06-{day:02d}',
                'actual_qty_completed': str(Decimal(qty).quantize(Decimal('0.0001'))),
            }, format='json')

        # ---- (d) half of one line ------------------------------------------
        half = item.quantity / 2
        expected_half = (item.weight_pct / 2).quantize(Decimal('0.0001'))
        response = post_progress(10, half)
        response_data = getattr(response, 'data', {}) or {}
        new_pct = (getattr(client.get(f'{base}/boq-progress/'), 'data', {}) or {}).get('physical_pct', '?')
        ok = (response.status_code == 201 and new_pct == str(expected_half))
        report('d. 50% of one line recorded; contract % = half of its weight',
               ok, f'HTTP {response.status_code}, got {new_pct}, expected {expected_half}')

        # ---- (e) above BOQ quantity ----------------------------------------
        over = item.quantity * Decimal('1.5')
        response = post_progress(20, over)
        response_data = getattr(response, 'data', {}) or {}
        flagged = response_data.get('exceeds_contract_qty') if response.status_code == 201 else None
        body = getattr(client.get(f'{base}/boq-progress/'), 'data', {}) or {}
        new_pct = body.get('physical_pct', '?')
        over_list = body.get('over_quantity', [])
        ok = (response.status_code == 201 and flagged is True
              and new_pct == str(item.weight_pct)
              and any(entry['item_no'] == item.item_no for entry in over_list))
        report('e. over-quantity record flagged, line capped at its weight',
               ok, f'flag={flagged}, got {new_pct}, expected {item.weight_pct}, '
                   f'over_quantity={len(over_list)} item(s)')

        # ---- (f) second import is blocked -----------------------------------
        second = post_upload('confirm')
        second_data = getattr(second, 'data', {}) or {}
        blocked_1 = second.status_code == 409
        detail_1 = second_data.get('detail', second_data.get('replacement', ''))
        self.stdout.write(f'       second confirm (no replace): HTTP {second.status_code} — {detail_1}')

        second = post_upload('confirm', {'replace': 'true'})
        second_data = getattr(second, 'data', {}) or {}
        blocked_2 = second.status_code == 409
        detail_2 = second_data.get('detail', second_data.get('replacement', ''))
        self.stdout.write(f'       second confirm (replace=true): HTTP {second.status_code} — {detail_2}')
        report('f. second import blocked (BOQ locked by physical progress)',
               blocked_1 and blocked_2)

        # ---- (g) IPC BOQ breakdown ----------------------------------------
        from contracts.models import IPC
        from contracts.services.money import money
        item.refresh_from_db()
        first_amount = money(item.quantity / 2 * item.unit_rate_etb)
        ipc = IPC.objects.create(
            contract=contract, ipc_number='IPC1', certified_amount=first_amount)
        breakdown_url = f'/api/contracts/ipcs/{ipc.pk}/boq-breakdown/'

        pending = client.get(breakdown_url)
        pending_data = getattr(pending, 'data', {}) or {}
        ok = (pending.status_code == 200 and pending_data.get('verdict') == 'pending'
              and len(pending_data.get('lines', [])) == 125)
        report('g. boq-breakdown lists all 125 lines, verdict pending', ok,
               f'HTTP {pending.status_code}, lines={len(pending_data.get("lines", []))}')

        # match: half of the measured line -> line total == certified_amount
        match = client.put(breakdown_url, {
            'lines': [{'boq_item': str(item.pk), 'quantity_this_period': str(item.quantity / 2)}],
        }, format='json')
        match_data = getattr(match, 'data', {}) or {}
        ipc.refresh_from_db()
        ok = (match.status_code == 200 and match_data.get('verdict') == 'green'
              and ipc.boq_status == 'complete' and ipc.boq_difference == Decimal('0.00'))
        report('g. breakdown match -> green, boq_status complete', ok,
               f'HTTP {match.status_code}, diff={match_data.get("difference")}')

        # mismatch: change certified_amount -> status recomputes, lines unreconciled
        ipc.certified_amount = first_amount + Decimal('500')
        ipc.save()
        mismatched = client.get(breakdown_url)
        mismatched_data = getattr(mismatched, 'data', {}) or {}
        line_after = next(l for l in mismatched_data.get('lines', [])
                          if l['item_no'] == item.item_no)
        ok = (ipc.boq_status == 'mismatch' and mismatched_data.get('verdict') == 'warning'
              and line_after.get('unreconciled') is True)
        report('g. certified_amount change -> mismatch + unreconciled line', ok,
               f'status={ipc.boq_status}, diff={ipc.boq_difference}')

        # cap violation: cumulative (incl. physical-progress-independent later IPCs)
        # half done already; requesting more than the remaining headroom is refused
        remaining_headroom = item.quantity - item.quantity / 2
        over_put = client.put(breakdown_url, {
            'lines': [{'boq_item': str(item.pk),
                       'quantity_this_period': str(remaining_headroom + Decimal('1'))}],
        }, format='json')
        over_data = getattr(over_put, 'data', {}) or {}
        ok = (over_put.status_code == 400
              and any(v['item_no'] == item.item_no for v in over_data.get('lines', [])))
        report('g. over-quantity IPC line rejected with offending lines listed', ok,
               f'HTTP {over_put.status_code}, violations={len(over_data.get("lines", []))}')
