from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.admin.access import allow_permission, only_admins
from app.auth.service import require_phone
from app.core.deps import AdminDep, ClientIpDep, DbDep, PlayerDep, ResourcesDep
from app.core.idempotency import Applied, IdempotencyKeyHeader, run_once
from app.ledger import report, service
from app.ledger.limits import check_adjuster
from app.models import Permission
from app.schemas.coins import (
    CoinAdjustIn,
    CoinAdjustOut,
    CoinEntryOut,
    CoinReportOut,
    CoinsOut,
)

router = APIRouter(tags=["coins"])
admin_router = APIRouter()


@router.get("/me/coins", response_model=CoinsOut)
async def my_coins(
    context: PlayerDep,
    db: DbDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    before: Annotated[int | None, Query(ge=1)] = None,
) -> CoinsOut:
    entries = await service.entries_for(db, context.user.id, limit, before)
    return CoinsOut(
        balance=await service.balance_of(db, context.user.id),
        entries=[
            CoinEntryOut.model_validate(entry).model_copy(update={"room_size": size})
            for entry, size in entries
        ],
        next_before=entries[-1][0].sequence if len(entries) == limit else None,
    )


@admin_router.get(
    "/reports/coins", response_model=CoinReportOut, dependencies=[Depends(only_admins)]
)
async def coin_report(
    db: DbDep, since: date | None = None, until: date | None = None
) -> CoinReportOut:
    return await report.coin_report(db, since, until)


@admin_router.post(
    "/coins/adjust",
    response_model=CoinAdjustOut,
    dependencies=[Depends(allow_permission(Permission.ADJUST_COINS))],
)
async def adjust_coins(
    data: CoinAdjustIn,
    context: AdminDep,
    db: DbDep,
    resources: ResourcesDep,
    ip_address: ClientIpDep,
    idempotency_key: IdempotencyKeyHeader,
) -> CoinAdjustOut:
    admin_id = context.user.id
    phone = require_phone(resources, data.phone)

    async def action() -> Applied:
        await check_adjuster(db, resources.settings, admin_id, data.amount)
        user_id = await service.player_id_by_phone(db, phone)
        balance = await service.adjust_balance(
            db,
            admin_id=admin_id,
            user_id=user_id,
            amount=data.amount,
            note=data.note,
            ip_address=ip_address,
        )
        return Applied(CoinAdjustOut(user_id=user_id, balance=balance).model_dump(mode="json"))

    applied = await run_once(
        db, admin_id, idempotency_key, "coins.adjust", data.model_dump(), action
    )
    return CoinAdjustOut.model_validate(applied.body)
