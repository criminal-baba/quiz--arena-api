from fastapi import APIRouter, Depends

from app.admin.access import only_admins, only_super_admin
from app.core.deps import AdminDep, ClientIpDep, DbDep
from app.questions import game_settings, stock
from app.schemas.stock import GameSettingsOut, GameSettingsUpdate, StockOut

admin_router = APIRouter()


@admin_router.get("/stock", response_model=StockOut)
async def question_stock(db: DbDep) -> StockOut:
    report = await stock.report(db)
    await db.commit()
    return report


@admin_router.get(
    "/settings/game", response_model=GameSettingsOut, dependencies=[Depends(only_admins)]
)
async def read_settings(db: DbDep) -> GameSettingsOut:
    row = await game_settings.load(db)
    await db.commit()
    await db.refresh(row)
    return GameSettingsOut.model_validate(row)


@admin_router.patch(
    "/settings/game", response_model=GameSettingsOut, dependencies=[Depends(only_super_admin)]
)
async def change_settings(
    data: GameSettingsUpdate, context: AdminDep, db: DbDep, ip_address: ClientIpDep
) -> GameSettingsOut:
    row = await game_settings.update(db, data, context.user.id, ip_address)
    out = GameSettingsOut.model_validate(row)
    await db.commit()
    return out
