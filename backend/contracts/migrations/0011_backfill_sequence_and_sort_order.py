"""
Data migration for existing rows (nothing is converted or recalculated):

* IPC.sequence      <- first number in ipc_number ("IPC10" -> 10, "ipc2" -> 2);
                       IPCs without a number, or whose number is already taken
                       in the contract, get the next free number.
* BOQSection.sort_order and BOQItem.sort_order <- natural numeric order of the
  codes ("1.1.2" before "1.1.10"), counted per contract.

Existing IPC rows keep boq_status = 'pending'; existing IPCLineItem rows keep
their typed amounts and have no quantity.
"""
import re

from django.db import migrations


def natural_key(code):
    parts = [p for p in re.split(r'[.\s]+', code or '') if p]
    return [(0, int(p), '') if p.isdigit() else (1, 0, p.lower()) for p in parts]


def backfill(apps, schema_editor):
    Contract = apps.get_model('contracts', 'Contract')
    IPC = apps.get_model('contracts', 'IPC')
    BOQSection = apps.get_model('contracts', 'BOQSection')
    BOQItem = apps.get_model('contracts', 'BOQItem')

    # Idempotent: only rows that are still unset (0) are filled in, and they are
    # placed after any value that already exists, so running this again never
    # renumbers or reorders rows that already have a position.
    for contract_id in Contract.objects.values_list('pk', flat=True):
        ipcs = list(IPC.objects.filter(contract_id=contract_id).order_by('created_at'))

        def number_of(ipc):
            match = re.search(r'\d+', ipc.ipc_number or '')
            return int(match.group()) if match else None

        taken = {i.sequence for i in ipcs if i.sequence}
        todo = [i for i in ipcs if not i.sequence]
        numbered = sorted((i for i in todo if number_of(i) is not None),
                          key=lambda i: (number_of(i), i.created_at))
        unnumbered = [i for i in todo if number_of(i) is None]
        for ipc in numbered:
            wanted = number_of(ipc)
            while wanted in taken:
                wanted += 1
            taken.add(wanted)
            ipc.sequence = wanted
        for ipc in unnumbered:
            wanted = max(taken, default=0) + 1
            taken.add(wanted)
            ipc.sequence = wanted
        IPC.objects.bulk_update(todo, ['sequence'])

        for model, code_field in ((BOQSection, 'code'), (BOQItem, 'item_no')):
            rows = list(model.objects.filter(contract_id=contract_id))
            todo = sorted((r for r in rows if not r.sort_order),
                          key=lambda r: natural_key(getattr(r, code_field)))
            position = max((r.sort_order for r in rows), default=0)
            for row in todo:
                position += 1
                row.sort_order = position
            model.objects.bulk_update(todo, ['sort_order'])


class Migration(migrations.Migration):

    dependencies = [
        ('contracts', '0010_boq_ipc_progress_fields'),
    ]

    operations = [
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
