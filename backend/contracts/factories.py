"""Small helpers that build the minimum objects the contracts tests need."""
import itertools
from datetime import date
from decimal import Decimal

from accounts.models import Organization, OrganizationType, User
from contracts.models import Contract, IPC
from geography.models import (
    Region, Zone, Woreda, ProjectType, WaterSource,
    IrrigationTechnology, IrrigationSystem, ProjectCategory, FinancingSource,
)
from projects.models import Project

_counter = itertools.count(1)


def make_user(role='admin', region=None):
    n = next(_counter)
    return User.objects.create_user(
        email=f'user{n}@example.com', password='pass',
        full_name=f'User {n}', role=role, region=region,
    )


def make_project(region=None):
    n = next(_counter)
    region = region or Region.objects.create(name=f'Region {n}')
    zone = Zone.objects.create(name=f'Zone {n}', region=region)
    woreda = Woreda.objects.create(name=f'Woreda {n}', zone=zone)
    return Project.objects.create(
        project_code=f'P-{n:03d}', project_name=f'Project {n}',
        region=region, zone=zone, woreda=woreda,
        project_type=ProjectType.objects.create(name=f'Type {n}'),
        water_source=WaterSource.objects.create(name=f'Source {n}'),
        irrigation_technology=IrrigationTechnology.objects.create(name=f'Tech {n}'),
        irrigation_system=IrrigationSystem.objects.create(name=f'System {n}'),
        category=ProjectCategory.objects.create(name=f'Category {n}'),
        financing_source=FinancingSource.objects.create(name=f'Financing {n}'),
    )


def make_contract(amount='2600000.00', number=None, project=None):
    n = next(_counter)
    contractor = Organization.objects.create(
        name=f'Contractor {n}', org_type=OrganizationType.CONTRACTOR)
    return Contract.objects.create(
        project=project or make_project(),
        contract_number=number or f'C-{n:03d}',
        contractor_org=contractor,
        contract_amount=Decimal(amount),
    )


def make_ipc(contract, number, certified, paid='0', ipc_date=None, approved=True):
    day = ipc_date or date(2026, 1, 1)
    return IPC.objects.create(
        contract=contract, ipc_number=number,
        certified_amount=Decimal(certified), paid_amount=Decimal(paid),
        ipc_date=day,
        approved_date=day if approved else None,
    )
