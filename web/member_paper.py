from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Header, HTTPException, Request as FastAPIRequest
from pydantic import BaseModel, Field
from psycopg.types.json import Jsonb

from auth import _current_user, _require_csrf, _db
from obsidian_paper_guidance import build_position_guidance

router = APIRouter(prefix="/api/v1/paper", tags=["member-paper"])

ASSET_SYMBOLS = {
    "BTC": "BTCUSDT", "ETH": "ETHUSDT", "SOL": "SOLUSDT",
    "XRP": "XRPUSDT", "DOGE": "DOGEUSDT", "BNB": "BNBUSDT", "HYPE": "HYPEUSDT",
}
FREE_ASSETS = {"BTC", "ETH", "SOL"}
STANDARD_ASSETS = {"BTC", "ETH", "SOL", "XRP"}
STRATEGIES = {"scalp", "snipe", "hold", "mixed"}
TIMEFRAMES = {5, 15, 60, 240}


class PreferencesBody(BaseModel):
    assets: list[str] = Field(min_length=1, max_length=7)
    strategies: list[str] = Field(min_length=1, max_length=4)
    timeframes: list[int] = Field(min_length=1, max_length=4)
    auto_trade: bool = False


class OpenPositionBody(BaseModel):
    asset: str
    direction: Literal["UP", "DOWN"]
    strategy: Literal["scalp", "snipe", "hold", "mixed"]
    timeframe_minutes: int
    notional: float = Field(default=100.0, gt=0, le=1000)
    note: str | None = Field(default=None, max_length=240)


def _entitlement(conn, user):
    if user.get("is_owner"):
        return "insane"
    grant = conn.execute(
        "SELECT plan FROM app_membership_grants WHERE user_id=%s AND (expires_at IS NULL OR expires_at>now())",
        (user["id"],),
    ).fetchone()
    if grant:
        return grant[0]
    billing = conn.execute(
        "SELECT plan,status FROM app_billing_accounts WHERE user_id=%s",
        (user["id"],),
    ).fetchone()
    if billing and billing[1] in ("active", "trialing") and billing[0] in ("standard", "premium", "insane"):
        return billing[0]
    return "free"


def _limits(plan):
    if plan == "insane":
        # Insane is a dedicated short-horizon scalp/snipe profile. It has more
        # market coverage, but fewer simultaneous positions and no hold mode.
        return {"assets": sorted(ASSET_SYMBOLS), "timeframes": [5, 15],
                "strategies": ["scalp", "snipe"], "auto_trade": False,
                "max_open": 2, "max_notional": 1000}
    if plan == "premium":
        return {"assets": sorted(ASSET_SYMBOLS), "timeframes": [5, 15, 60, 240],
                "strategies": ["scalp", "snipe", "hold", "mixed"], "auto_trade": True,
                "max_open": 5, "max_notional": 1000}
    if plan == "standard":
        return {"assets": sorted(STANDARD_ASSETS), "timeframes": [5, 15],
                "strategies": ["scalp", "snipe", "hold"], "auto_trade": False,
                "max_open": 3, "max_notional": 500}
    return {"assets": sorted(FREE_ASSETS), "timeframes": [5, 15],
            "strategies": ["scalp", "hold"], "auto_trade": False,
            "max_open": 1, "max_notional": 100}


def _ensure_preferences(conn, user_id, plan):
    limits = _limits(plan)
    inserted = conn.execute(
        """INSERT INTO obsidian_member_paper_preferences(user_id) VALUES(%s)
           ON CONFLICT(user_id) DO NOTHING RETURNING user_id""", (user_id,)
    ).fetchone()
    if inserted:
        conn.execute(
            """UPDATE obsidian_member_paper_preferences
               SET assets=%s,strategies=%s,timeframes=%s,auto_trade=%s,updated_at=now()
               WHERE user_id=%s""",
            (limits["assets"], limits["strategies"], limits["timeframes"],
             limits["auto_trade"], user_id),
        )
        return

    # Downgrades must immediately remove selections that the new tier cannot use.
    row = conn.execute(
        """SELECT assets,strategies,timeframes,auto_trade
           FROM obsidian_member_paper_preferences WHERE user_id=%s""", (user_id,)
    ).fetchone()
    if not row:
        return
    assets = [x for x in (row[0] or []) if x in limits["assets"]]
    strategies = [x for x in (row[1] or []) if x in limits["strategies"]]
    timeframes = sorted({int(x) for x in (row[2] or []) if int(x) in limits["timeframes"]})
    if not assets:
        assets = list(limits["assets"])
    if not strategies:
        strategies = list(limits["strategies"])
    if not timeframes:
        timeframes = list(limits["timeframes"])
    auto_trade = bool(row[3]) and bool(limits["auto_trade"])
    if (assets != list(row[0] or []) or strategies != list(row[1] or [])
            or timeframes != sorted(int(x) for x in (row[2] or []))
            or auto_trade != bool(row[3])):
        conn.execute(
            """UPDATE obsidian_member_paper_preferences
               SET assets=%s,strategies=%s,timeframes=%s,auto_trade=%s,updated_at=now()
               WHERE user_id=%s""",
            (assets, strategies, timeframes, auto_trade, user_id),
        )


def _account(conn, user_id, plan="free"):
    _ensure_preferences(conn, user_id, plan)
    row = conn.execute(
        """SELECT assets,strategies,timeframes,auto_trade
           FROM obsidian_member_paper_preferences WHERE user_id=%s""", (user_id,)
    ).fetchone()
    stats = conn.execute(
        """SELECT COALESCE(sum(realized_pnl),0),
                  count(*) FILTER (WHERE status='OPEN'),
                  count(*) FILTER (WHERE outcome='WIN'),
                  count(*) FILTER (WHERE outcome='LOSS'),
                  count(*) FILTER (WHERE outcome='FLIP'),
                  count(*) FILTER (WHERE outcome='TIE'),
                  count(*) FILTER (WHERE status='CLOSED')
           FROM obsidian_member_paper_positions WHERE user_id=%s""", (user_id,)
    ).fetchone()
    pnl, opened, wins, losses, flips, ties, closed = stats
    balance = max(0.0, 10000.0 + float(pnl or 0))
    history_rows = conn.execute(
        """SELECT id,asset,direction,strategy,timeframe_minutes,entry_price,exit_price,
                  notional,realized_pnl,net_return_pct,outcome,exit_reason,reasoning,
                  opened_at,closed_at,status,stop_price,target_price
           FROM obsidian_member_paper_positions WHERE user_id=%s
           ORDER BY created_at DESC LIMIT 40""", (user_id,)
    ).fetchall()
    history = []
    positions = []
    for r in history_rows:
        item = {
            "id": str(r[0]), "asset": r[1], "direction": r[2], "strategy": r[3],
            "timeframe": int(r[4]), "entry": float(r[5]), "exit": float(r[6]) if r[6] is not None else None,
            "notional": float(r[7]), "pnl": float(r[8]) if r[8] is not None else None,
            "net_pct": float(r[9]) if r[9] is not None else None, "outcome": r[10],
            "exit_reason": r[11], "reasoning": r[12] or {},
            "opened_at": r[13].isoformat() if r[13] else None,
            "closed_at": r[14].isoformat() if r[14] else None, "status": r[15],
            "stop": float(r[16]) if r[16] is not None else None, "target": float(r[17]) if r[17] is not None else None,
        }
        if r[15] == "OPEN":
            try:
                from app import _request_json
                ticker = _request_json("https://data-api.binance.vision/api/v3/ticker/price?symbol=" + ASSET_SYMBOLS.get(r[1], r[1] + "USDT"))
                mark = float(ticker.get("price") or 0)
                if mark > 0:
                    gross_now = (mark / float(r[5]) - 1) * 100
                    if r[2] == "DOWN":
                        gross_now = (float(r[5]) - mark) / float(r[5]) * 100
                    net_now = gross_now - 0.30
                    item["mark_price"] = mark
                    item["unrealized_pnl"] = round(float(r[7]) * net_now / 100, 4)
                    item["current_return_pct"] = round(net_now, 4)
                    reason = r[12] or {}
                    scalp = reason.get("scalp_intelligence") or {}
                    guidance = build_position_guidance(
                        direction=r[2], entry_price=float(r[5]), mark_price=mark,
                        stop_price=float(r[16] or 0), target_price=float(r[17] or 0),
                        strategy=r[3], peak_return_pct=scalp.get("peak_return_pct", 0),
                        trail_active=bool(scalp.get("trail_active")),
                        estimated_cost_pct=float((reason.get("risk") or {}).get("estimated_round_trip_cost_pct", 0.30)),
                    )
                    item["guidance"] = guidance
                    if r[3] == "scalp" and int(r[4]) == 5:
                        calibration = {"buy_rate": None, "sell_rate": None,
                                       "buy_sample": 0, "sell_sample": 0,
                                       "minimum_sample": 10}
                        samples = conn.execute(
                            """SELECT direction,count(*),
                                      count(*) FILTER (WHERE outcome='WIN')
                               FROM obsidian_member_paper_positions
                               WHERE user_id=%s AND asset=%s
                                 AND timeframe_minutes=5 AND strategy='scalp'
                                 AND outcome IN ('WIN','LOSS')
                               GROUP BY direction""",
                            (user_id, r[1]),
                        ).fetchall()
                        for side, sample, wins_for_side in samples:
                            key = "buy" if side == "UP" else "sell"
                            calibration[key + "_sample"] = int(sample)
                            if int(sample) >= 10:
                                calibration[key + "_rate"] = round(
                                    100.0 * int(wins_for_side) / int(sample), 1
                                )
                        item["scalp_calibration"] = calibration
            except Exception:
                item["mark_price"] = None
                item["unrealized_pnl"] = None
                item["current_return_pct"] = None
            positions.append(item)
        history.append(item)
    outcomes = [r[0] for r in conn.execute(
        """SELECT outcome FROM obsidian_member_paper_positions
           WHERE user_id=%s AND status='CLOSED' AND outcome IS NOT NULL
           ORDER BY closed_at DESC,id DESC LIMIT 200""", (user_id,)
    ).fetchall()]
    # FLIPs and ties are tracked separately; they do not become losses or
    # interrupt a win/loss streak. Streaks use only settled directional outcomes.
    directional = [value for value in outcomes if value in ("WIN", "LOSS")]
    streak_type = directional[0] if directional else None
    current_streak = 0
    for outcome in directional:
        if outcome != streak_type:
            break
        current_streak += 1
    best, run = 0, 0
    for outcome in reversed(directional):
        run = run + 1 if outcome == "WIN" else 0
        best = max(best, run)

    strategy_rows = conn.execute(
        """SELECT strategy,outcome FROM obsidian_member_paper_positions
           WHERE user_id=%s AND status='CLOSED' AND outcome IS NOT NULL
           ORDER BY closed_at DESC,id DESC LIMIT 1000""", (user_id,)
    ).fetchall()
    open_strategy_rows = conn.execute(
        """SELECT strategy,count(*) FROM obsidian_member_paper_positions
           WHERE user_id=%s AND status='OPEN' GROUP BY strategy""", (user_id,)
    ).fetchall()
    open_by_strategy = {name: int(count or 0) for name, count in open_strategy_rows}
    strategy_stats = {}
    for strategy in ("scalp", "snipe", "hold", "mixed"):
        strategy_outcomes = [value for name, value in strategy_rows if name == strategy]
        directional_strategy = [value for value in strategy_outcomes if value in ("WIN", "LOSS")]
        current_type = directional_strategy[0] if directional_strategy else None
        current_run = 0
        for value in directional_strategy:
            if value != current_type:
                break
            current_run += 1
        best_run = run_length = 0
        for value in reversed(directional_strategy):
            run_length = run_length + 1 if value == "WIN" else 0
            best_run = max(best_run, run_length)
        wins_for_strategy = strategy_outcomes.count("WIN")
        losses_for_strategy = strategy_outcomes.count("LOSS")
        flips_for_strategy = strategy_outcomes.count("FLIP")
        ties_for_strategy = strategy_outcomes.count("TIE")
        strategy_stats[strategy] = {
            "settled": len(strategy_outcomes), "open": open_by_strategy.get(strategy, 0),
            "total": len(strategy_outcomes) + open_by_strategy.get(strategy, 0),
            "wins": wins_for_strategy,
            "losses": losses_for_strategy, "flips": flips_for_strategy,
            "ties": ties_for_strategy, "current_streak": current_run,
            "current_streak_type": current_type, "best_win_streak": best_run,
            "win_rate": round(100 * wins_for_strategy / (wins_for_strategy + losses_for_strategy), 1)
                if wins_for_strategy + losses_for_strategy else None,
        }
    unrealized = sum(float(p.get("unrealized_pnl") or 0) for p in positions)
    return {
        "starting_balance": 10000.0, "balance": round(balance + unrealized, 2),
        "realized_pnl": round(float(pnl or 0), 2), "unrealized_pnl": round(unrealized, 2),
        "open": int(opened or 0),
        "wins": int(wins or 0), "losses": int(losses or 0), "flips": int(flips or 0),
        "ties": int(ties or 0), "closed": int(closed or 0),
        "win_rate": round(100 * int(wins or 0) / (int(wins or 0) + int(losses or 0)), 1)
            if int(wins or 0) + int(losses or 0) else None,
        "current_streak": current_streak, "current_streak_type": streak_type,
        "best_win_streak": best, "strategy_stats": strategy_stats,
        "snipe_stats": strategy_stats["snipe"],
        "preferences": {
            "assets": list(row[0]), "strategies": list(row[1]),
            "timeframes": list(row[2]), "auto_trade": bool(row[3]),
        }, "positions": positions, "history": history,
    }


@router.get("/dashboard")
def paper_dashboard(request: FastAPIRequest):
    user = _current_user(request)
    with _db() as conn:
        plan = _entitlement(conn, user)
        limits = _limits(plan)
        account = _account(conn, user["id"], plan)
    return {"ok": True, "plan": plan, "limits": limits, "account": account,
            "engine": {"mode": "SIMULATED_ONLY", "worker_settlement": True}}


@router.put("/preferences")
def save_preferences(body: PreferencesBody, request: FastAPIRequest,
                     x_csrf_token: str | None = Header(default=None)):
    _require_csrf(request, x_csrf_token)
    user = _current_user(request)
    assets = list(dict.fromkeys(x.upper().strip() for x in body.assets))
    strategies = list(dict.fromkeys(x.lower().strip() for x in body.strategies))
    timeframes = sorted(set(body.timeframes))
    with _db() as conn:
        plan = _entitlement(conn, user)
        limits = _limits(plan)
        if not assets or any(x not in limits["assets"] for x in assets):
            raise HTTPException(status_code=403, detail="One or more selected currencies are not included in your plan")
        if not strategies or any(x not in limits["strategies"] for x in strategies):
            raise HTTPException(status_code=403, detail="One or more trading styles require an upgrade")
        if not timeframes or any(x not in limits["timeframes"] for x in timeframes):
            raise HTTPException(status_code=403, detail="One or more timeframes require an upgrade")
        if body.auto_trade and not limits["auto_trade"]:
            raise HTTPException(status_code=403, detail="Background auto-trading preferences are a Premium feature")
        conn.execute(
            """INSERT INTO obsidian_member_paper_preferences
               (user_id,assets,strategies,timeframes,auto_trade,updated_at)
               VALUES(%s,%s,%s,%s,%s,now())
               ON CONFLICT(user_id) DO UPDATE SET assets=EXCLUDED.assets,
                 strategies=EXCLUDED.strategies,timeframes=EXCLUDED.timeframes,
                 auto_trade=EXCLUDED.auto_trade,updated_at=now()""",
            (user["id"], assets, strategies, timeframes, body.auto_trade),
        )
        account = _account(conn, user["id"], plan)
    return {"ok": True, "plan": plan, "account": account}


@router.post("/positions")
def open_paper_position(body: OpenPositionBody, request: FastAPIRequest,
                        x_csrf_token: str | None = Header(default=None)):
    _require_csrf(request, x_csrf_token)
    user = _current_user(request)
    asset = body.asset.upper().strip()
    with _db() as conn:
        plan = _entitlement(conn, user)
        limits = _limits(plan)
        if asset not in limits["assets"] or body.strategy not in limits["strategies"] or body.timeframe_minutes not in limits["timeframes"]:
            raise HTTPException(status_code=403, detail="This market or strategy is not included in your plan")
        _ensure_preferences(conn, user["id"], plan)
        selected = conn.execute(
            "SELECT assets,strategies,timeframes FROM obsidian_member_paper_preferences WHERE user_id=%s",
            (user["id"],)
        ).fetchone()
        if asset not in selected[0] or body.strategy not in selected[1] or body.timeframe_minutes not in selected[2]:
            raise HTTPException(status_code=400, detail="Choose a market, style and timeframe from your saved personal settings first")
        open_count = conn.execute(
            "SELECT count(*) FROM obsidian_member_paper_positions WHERE user_id=%s AND status='OPEN'", (user["id"],)
        ).fetchone()[0]
        if int(open_count) >= limits["max_open"]:
            raise HTTPException(status_code=409, detail="Your plan's open-position limit has been reached")
        account = _account(conn, user["id"], plan)
        notional = min(float(body.notional), float(limits["max_notional"]), max(0.0, account["balance"] * 0.10))
        if notional < 5:
            raise HTTPException(status_code=409, detail="Your virtual balance is too low for another position")
        from app import _request_json
        symbol = ASSET_SYMBOLS[asset]
        ticker = _request_json("https://data-api.binance.vision/api/v3/ticker/price?symbol=" + symbol)
        price = float(ticker.get("price") or 0)
        if price <= 0:
            raise HTTPException(status_code=503, detail="A fresh market price is unavailable; no simulated trade was opened")
        scalp_runner = body.strategy == "scalp" and body.timeframe_minutes == 5
        target_pct = 10.0 if scalp_runner else stop_pct * (1.5 if body.strategy != "snipe" else 1.8)
        sign = 1 if body.direction == "UP" else -1
        stop = price * (1 - sign * stop_pct / 100)
        target = price * (1 + sign * target_pct / 100)
        holding_minutes = 30 if scalp_runner else body.timeframe_minutes
        expires = datetime.now(timezone.utc).timestamp() + holding_minutes * 60
        position_id = str(uuid.uuid4())
        reason = {
            "source": "member_manual_paper_entry",
            "strategy": body.strategy, "member_note": (body.note or "").strip(),
            "entry_explanation": "Member-selected simulated entry. This is not an AI signal or a live-money order.",
            "stop_price": stop, "target_price": target,
            "risk": {"stop_distance_pct": stop_pct, "target_distance_pct": target_pct,
                     "estimated_round_trip_cost_pct": 0.30},
        }
        if scalp_runner:
            reason["scalp_intelligence"] = {
                "first_profit_review_pct": 1.0,
                "stretch_targets_pct": [2.0, 5.0, 10.0],
                "target_policy": "Review net profit at 1%; the paper worker trails protection and allows a runner up to 30 minutes. Stretch targets are not guaranteed.",
                "peak_return_pct": 0.0, "trail_active": False,
            }
        conn.execute(
            """INSERT INTO obsidian_member_paper_positions
               (id,user_id,asset,symbol,direction,strategy,timeframe_minutes,entry_price,
                notional,stop_price,target_price,opened_at,expires_at,reasoning)
               VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now(),to_timestamp(%s),%s)""",
            (position_id, user["id"], asset, symbol, body.direction, body.strategy,
             body.timeframe_minutes, price, notional, stop, target, expires,
             Jsonb(reason)),
        )
        return {"ok": True, "position_id": position_id, "asset": asset,
                "direction": body.direction, "entry_price": price, "notional": round(notional, 2),
                "stop_price": stop, "target_price": target, "status": "OPEN",
                "note": "Paper position opened. No real order was sent."}


@router.post("/positions/{position_id}/close")
def close_paper_position(position_id: str, request: FastAPIRequest,
                         x_csrf_token: str | None = Header(default=None)):
    _require_csrf(request, x_csrf_token)
    user = _current_user(request)
    with _db() as conn:
        row = conn.execute(
            """SELECT symbol,direction,entry_price,notional FROM obsidian_member_paper_positions
               WHERE id=%s AND user_id=%s AND status='OPEN' FOR UPDATE""", (position_id, user["id"])
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Open paper position not found")
        from app import _request_json
        ticker = _request_json("https://data-api.binance.vision/api/v3/ticker/price?symbol=" + row[0])
        exit_price = float(ticker.get("price") or 0)
        if exit_price <= 0:
            raise HTTPException(status_code=503, detail="Fresh exit price unavailable; position remains open")
        gross = (exit_price / float(row[2]) - 1) * 100
        if row[1] == "DOWN":
            gross = (float(row[2]) - exit_price) / float(row[2]) * 100
        net = gross - 0.30
        pnl = float(row[3]) * net / 100
        outcome = "WIN" if pnl > 0 else ("LOSS" if pnl < 0 else "TIE")
        updated = conn.execute(
            """UPDATE obsidian_member_paper_positions
               SET status='CLOSED',exit_price=%s,realized_pnl=%s,net_return_pct=%s,
                   outcome=%s,exit_reason='MEMBER_CLOSED',closed_at=now()
               WHERE id=%s AND user_id=%s AND status='OPEN'""",
            (exit_price, pnl, net, outcome, position_id, user["id"]),
        )
        if updated.rowcount != 1:
            raise HTTPException(status_code=409, detail="Position was already closed")
    return {"ok": True, "outcome": outcome, "realized_pnl": round(pnl, 4),
            "net_return_pct": round(net, 4), "note": "Simulated position closed at the latest available price."}

@router.post("/positions/{position_id}/flip")
def flip_paper_position(position_id: str, request: FastAPIRequest,
                        x_csrf_token: str | None = Header(default=None)):
    """Close the original call as a FLIP (not a loss) and open the opposite paper side."""
    _require_csrf(request, x_csrf_token)
    user = _current_user(request)
    with _db() as conn:
        row = conn.execute(
            """SELECT asset,symbol,direction,strategy,timeframe_minutes,entry_price,notional
               FROM obsidian_member_paper_positions
               WHERE id=%s AND user_id=%s AND status='OPEN' FOR UPDATE""",
            (position_id, user["id"]),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Open paper position not found")
        asset, symbol, old_direction, strategy, timeframe, entry, notional = row
        from app import _request_json
        ticker = _request_json("https://data-api.binance.vision/api/v3/ticker/price?symbol=" + symbol)
        price = float(ticker.get("price") or 0)
        if price <= 0:
            raise HTTPException(status_code=503, detail="Fresh market price unavailable; no flip was recorded")
        gross = (price / float(entry) - 1) * 100
        if old_direction == "DOWN":
            gross = (float(entry) - price) / float(entry) * 100
        net = gross - 0.30
        pnl = float(notional) * net / 100
        updated = conn.execute(
            """UPDATE obsidian_member_paper_positions
               SET status='CLOSED',exit_price=%s,realized_pnl=%s,net_return_pct=%s,
                   outcome='FLIP',exit_reason='MEMBER_FLIPPED',closed_at=now()
               WHERE id=%s AND user_id=%s AND status='OPEN'""",
            (price, pnl, net, position_id, user["id"]),
        )
        if updated.rowcount != 1:
            raise HTTPException(status_code=409, detail="Position was already closed")
        new_direction = "DOWN" if old_direction == "UP" else "UP"
        stop_pct = 0.35 if strategy == "scalp" else (0.55 if strategy == "snipe" else 1.0)
        scalp_runner = strategy == "scalp" and int(timeframe) == 5
        target_pct = 10.0 if scalp_runner else stop_pct * (1.8 if strategy == "snipe" else 1.5)
        sign = 1 if new_direction == "UP" else -1
        stop = price * (1 - sign * stop_pct / 100)
        target = price * (1 + sign * target_pct / 100)
        expires = datetime.now(timezone.utc).timestamp() + (30 if scalp_runner else int(timeframe)) * 60
        new_id = str(uuid.uuid4())
        reason = {"source": "member_flip", "flipped_from": old_direction,
                  "entry_explanation": "Member corrected the simulated direction. The original call is recorded separately as FLIP, not LOSS.",
                  "stop_price": stop, "target_price": target}
        if scalp_runner:
            reason["scalp_intelligence"] = {
                "first_profit_review_pct": 1.0, "stretch_targets_pct": [2.0, 5.0, 10.0],
                "target_policy": "Review net profit at 1%; extend only with active trailing protection.",
                "peak_return_pct": 0.0, "trail_active": False,
            }
        conn.execute(
            """INSERT INTO obsidian_member_paper_positions
               (id,user_id,asset,symbol,direction,strategy,timeframe_minutes,entry_price,
                notional,stop_price,target_price,opened_at,expires_at,reasoning)
               VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now(),to_timestamp(%s),%s)""",
            (new_id, user["id"], asset, symbol, new_direction, strategy, timeframe,
             price, notional, stop, target, expires, Jsonb(reason)),
        )
    return {"ok": True, "outcome": "FLIP", "realized_pnl": round(pnl, 4),
            "new_position_id": new_id, "new_direction": new_direction,
            "entry_price": price, "note": "Original paper call recorded as FLIP; opposite simulated position opened. No real order sent."}
