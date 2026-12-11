"""Public editorial and advertising surfaces for Jarvis Enterprises.

Ads are deliberately limited to public educational pages. Never render ad code
inside authenticated dashboards, account pages, or private assistant chats.
"""
from __future__ import annotations

import html
import os
from fastapi import APIRouter, HTTPException, Request as FastAPIRequest
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from auth import _current_user, _db

router = APIRouter(tags=["public monetization"])

GUIDES = {
    "market-structure": {
        "title": "Market Structure: Trends, Swings, and Breaks",
        "description": "A practical guide to higher highs, higher lows, lower highs, lower lows, and market structure shifts.",
        "intro": "Market structure is the sequence of swing highs and swing lows that describes how price is behaving. It is a framework for organizing evidence, not a promise about the next candle.",
        "sections": [
            ("Higher highs and higher lows", "An uptrend is commonly described by successive swing highs that exceed prior swing highs and swing lows that remain above prior swing lows. A higher high shows buyers were able to push price beyond the previous swing peak. A higher low shows that buyers returned before price broke the prior swing low. The pattern is stronger when volume and executed buying support the move."),
            ("Lower highs and lower lows", "A downtrend commonly forms lower swing highs and lower swing lows. Sellers are able to push price to new lows, while rebounds fail below earlier peaks. A lower high can be an early warning that upside momentum is weakening, but it is not a short-entry signal by itself."),
            ("Break of structure and change of character", "A break of structure occurs when price moves through a meaningful prior swing level. A change of character describes an early shift in the sequence of swings. Traders should define the swing level before the break, wait for a candle close when appropriate, and check whether the move has participation rather than relying on a brief wick."),
            ("Confirmation and invalidation", "Structure becomes more useful when combined with volume, volatility, liquidity, order-book behavior, and a higher timeframe. A trade plan should state the exact level that invalidates the idea. If price crosses that level, the original thesis is no longer intact.")
        ],
    },
    "order-books-and-liquidity": {
        "title": "Order Books, Liquidity, and Wall Breaks",
        "description": "Understand bids, asks, spread, depth, absorption, liquidity, and why visible walls can be misleading.",
        "intro": "An order book is a snapshot of resting limit orders. It helps describe displayed liquidity, but it does not show every intention or guarantee that displayed orders will remain available.",
        "sections": [
            ("Bids, asks, and spread", "Bids are displayed buy limit orders and asks are displayed sell limit orders. The best bid is the highest displayed buy price; the best ask is the lowest displayed sell price. Their difference is the spread. A narrow spread can indicate a more competitive market, while a widening spread can signal thinner liquidity or elevated uncertainty."),
            ("Depth and imbalance", "Depth measures displayed size across price levels. Comparing bid-side and ask-side notional can show whether displayed liquidity is skewed. Imbalance is context, not a standalone forecast: orders can be cancelled, replenished, hidden, or overwhelmed by aggressive market orders."),
            ("Absorption and executed flow", "Absorption occurs when aggressive buying or selling meets resting liquidity and price struggles to move through it. To distinguish absorption from a temporary wall, compare the book snapshot with executed trades, price response, and whether liquidity replenishes after being hit."),
            ("Wall breaks and spoofing risk", "A wall break is more credible when actual trades execute through the level, the book does not immediately refill against the move, and price holds beyond the level. A large displayed order that disappears before execution should not be counted as executed demand or supply.")
        ],
    },
    "risk-and-exits": {
        "title": "Trade Risk, Entries, and Profit Protection",
        "description": "How to define an entry, invalidation, position size, partial exits, and trailing protection before a trade.",
        "intro": "A disciplined trade plan defines the risk before entry. A directional opinion without an entry, invalidation level, and exit plan is not a complete trade setup.",
        "sections": [
            ("Entry price and entry zone", "An entry price is the planned price at which a position is opened. An entry zone is a bounded range where the setup may remain valid. A market order can fill at a different price because of spread, slippage, and changing liquidity, so a displayed reference price is not a guaranteed execution price."),
            ("Stop and invalidation", "A stop is an exit instruction or threshold intended to limit downside. An invalidation level is where the reason for the trade no longer holds. Stops do not guarantee the exact fill price during gaps, fast markets, or low liquidity."),
            ("Partial profit-taking", "A trader may reduce exposure in stages as price reaches planned targets. For example, a plan might close a portion at the first target and trail the remainder. The split should be tested against fees, slippage, volatility, and the strategy's historical outcomes."),
            ("Trailing protection", "A trailing stop follows favorable price movement and is intended to protect some open profit if price reverses. It can also exit too early in noisy markets. A trailing rule should be defined before entry and evaluated on out-of-sample results."),
            ("Win rate is not the whole result", "Win rate alone ignores the size of wins and losses, fees, slippage, and drawdowns. A strategy with a high win rate can still lose money if its losing trades are much larger than its winners. Track expectancy, profit factor, maximum drawdown, sample size, and performance across different market conditions.")
        ],
    },
    "scalp-snipe-and-hold": {
        "title": "Scalps, Snipes, Initial Calls, Flips, and Holds",
        "description": "A glossary of short-horizon trading styles and the evidence each setup should require.",
        "intro": "Different trading styles need different entry rules and exit horizons. They should not be treated as interchangeable labels for the same signal.",
        "sections": [
            ("Initial call", "An initial call is the primary directional assessment for a market and timeframe. It should include the direction, reference price, entry zone, invalidation, targets, evidence sources, and the conditions that would change the view."),
            ("Scalp", "A scalp seeks a relatively small move over a short holding period. It usually depends on immediate liquidity, spread, executed flow, volatility, and a clearly defined stop. A scalp should not quietly become a long hold when price moves against the plan."),
            ("Snipe", "A snipe is a selective entry triggered by a specific confluence or level. The trigger should be precise and measurable. If the market does not reach the trigger or the evidence deteriorates, the correct result is no entry."),
            ("Flip", "A flip changes the directional view after new evidence contradicts the original thesis. A flip should record the old call, the new evidence, the new entry, and the separate outcome category. It should not rewrite the original historical result."),
            ("Hold", "A hold keeps an existing position while the broader structure and risk conditions remain favorable. It needs a maximum risk limit, a trailing or structural exit, and a rule for reducing exposure when momentum weakens.")
        ],
    },
}


def _ads_markup() -> str:
    client = os.getenv("ADSENSE_CLIENT_ID", "").strip()
    slot = os.getenv("ADSENSE_LEARN_SLOT", "").strip()
    if not client.startswith("ca-pub-") or not slot.isdigit():
        return ""
    safe_client = html.escape(client, quote=True)
    safe_slot = html.escape(slot, quote=True)
    return (
        f'<script async src="https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client={safe_client}" crossorigin="anonymous"></script>'
        '<div class="ad-wrap"><small>ADVERTISEMENT</small>'
        f'<ins class="adsbygoogle" style="display:block" data-ad-client="{safe_client}" data-ad-slot="{safe_slot}" data-ad-format="auto" data-full-width-responsive="true"></ins>'
        '<script>(adsbygoogle = window.adsbygoogle || []).push({});</script></div>'
    )


def _sponsor_markup() -> str:
    name = os.getenv("JARVIS_SPONSOR_NAME", "").strip()
    url = os.getenv("JARVIS_SPONSOR_URL", "").strip()
    copy = os.getenv("JARVIS_SPONSOR_COPY", "").strip()
    if not name or not url.startswith("https://"):
        return ""
    return (
        '<aside class="ad-wrap"><small>SPONSORED</small><p><b>' + html.escape(name) +
        '</b> · ' + html.escape(copy or "A Jarvis partner.") +
        ' <a href="' + html.escape(url, quote=True) +
        '" rel="sponsored nofollow noopener" target="_blank">Learn more</a></p></aside>'
    )


def _affiliate_markup() -> str:
    name = os.getenv("JARVIS_AFFILIATE_NAME", "").strip()
    url = os.getenv("JARVIS_AFFILIATE_URL", "").strip()
    disclosure = os.getenv("JARVIS_AFFILIATE_DISCLOSURE", "").strip()
    if not name or not url.startswith("https://") or not disclosure:
        return ""
    return (
        '<aside class="ad-wrap"><small>PARTNER RESOURCE</small><p>' +
        html.escape(disclosure) + ' <a href="' + html.escape(url, quote=True) +
        '" rel="sponsored nofollow noopener" target="_blank">' +
        html.escape(name) + '</a></p></aside>'
    )


def _page(slug: str, title: str, description: str, intro: str, sections: list[tuple[str, str]]) -> str:
    cards = "".join(
        f'<section><h2>{html.escape(heading)}</h2><p>{html.escape(body)}</p></section>'
        for heading, body in sections
    )
    links = "".join(
        f'<a href="/learn/{slug}">{html.escape(item["title"])}</a>'
        for slug, item in GUIDES.items() if item["title"] != title
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)} | Jarvis Enterprises</title><meta name="description" content="{html.escape(description, quote=True)}">
<meta name="robots" content="index,follow"><link rel="canonical" href="https://jarvis-enterprises-web.onrender.com/learn/{html.escape(slug, quote=True)}">
<style>
:root{{color-scheme:dark}}*{{box-sizing:border-box}}body{{margin:0;background:#07111e;color:#e9f2fc;font:16px/1.7 Inter,system-ui,sans-serif}}
header,main,footer{{width:min(920px,calc(100% - 32px));margin:auto}}header{{padding:32px 0 18px;border-bottom:1px solid #24364c}}header a{{color:#6de4f4;text-decoration:none;font-weight:800;letter-spacing:.12em;font-size:12px}}
h1{{font-size:clamp(30px,6vw,48px);line-height:1.12;margin:26px 0 12px}}.dek{{color:#9fb3c8;font-size:18px}}main{{padding:24px 0 50px}}.intro{{padding:18px 20px;border:1px solid #24435b;border-radius:16px;background:linear-gradient(120deg,#102438,#0d1929);font-size:17px}}
section{{padding:22px 0;border-bottom:1px solid #203047}}h2{{font-size:22px;margin:0 0 8px;color:#77e4ef}}p{{margin:0;color:#c5d2e0}}.ad-wrap{{margin:26px 0;padding:12px;border:1px dashed #34465b;border-radius:12px;min-height:90px}}.ad-wrap small{{display:block;color:#8297ab;font-size:10px;letter-spacing:.15em;margin-bottom:8px}}
nav{{display:flex;flex-wrap:wrap;gap:10px;margin-top:24px}}nav a{{color:#a9e8f0;border:1px solid #2a485c;border-radius:999px;padding:7px 12px;text-decoration:none;font-size:13px}}footer{{padding:20px 0 36px;color:#8094a8;font-size:12px}}
</style></head><body><header><a href="/">JARVIS ENTERPRISES</a> · <a href="/learn">LEARNING CENTER</a></header>
<main><h1>{html.escape(title)}</h1><p class="dek">{html.escape(description)}</p><div class="intro">{html.escape(intro)}</div>{_sponsor_markup()}{_affiliate_markup()}{_ads_markup()}{cards}
<h2>Explore more</h2><nav>{links}</nav></main><footer>Educational information only. Not investment advice. Market data and order-book snapshots can change rapidly; no strategy or win rate is guaranteed.</footer></body></html>"""


@router.get("/learn", response_class=HTMLResponse)
def learning_center():
    links = "".join(
        f'<li><a href="/learn/{slug}">{html.escape(item["title"])}</a><p>{html.escape(item["description"])}</p></li>'
        for slug, item in GUIDES.items()
    )
    body = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Jarvis Learning Center</title><meta name="description" content="Original guides to crypto market structure, order books, risk management, and trading strategies.">
<meta name="robots" content="index,follow"><style>body{{margin:0;background:#07111e;color:#e9f2fc;font:16px/1.7 system-ui}}main{{width:min(900px,calc(100% - 32px));margin:36px auto}}a{{color:#73e2ed}}li{{padding:18px 0;border-bottom:1px solid #25364b}}p{{color:#a9bacb}}.ad-wrap{{margin:26px 0;padding:12px;border:1px dashed #34465b;border-radius:12px;min-height:90px}}.ad-wrap small{{display:block;color:#8297ab;font-size:10px;letter-spacing:.15em}}</style></head>
<body><main><a href="/">JARVIS ENTERPRISES</a><h1>Market Intelligence Learning Center</h1>
<p>Clear, practical explanations of market structure, order books, liquidity, entries, exits, and trading risk. These guides are written to help readers understand the evidence behind a market decision—not to promise a result.</p>
{_sponsor_markup()}{_affiliate_markup()}{_ads_markup()}<ul>{links}</ul><p>Educational information only. Not investment advice.</p></main></body></html>"""
    return HTMLResponse(body)


@router.get("/learn/{slug}", response_class=HTMLResponse)
def learning_guide(slug: str):
    item = GUIDES.get(slug)
    if not item:
        return HTMLResponse("<h1>Guide not found</h1>", status_code=404)
    return HTMLResponse(_page(slug, item["title"], item["description"], item["intro"], item["sections"]))


@router.get("/api/v1/monetization/readiness")
def monetization_readiness():
    client = os.getenv("ADSENSE_CLIENT_ID", "").strip()
    slot = os.getenv("ADSENSE_LEARN_SLOT", "").strip()
    return JSONResponse({
        "ok": True,
        "ads_configured": client.startswith("ca-pub-") and slot.isdigit(),
        "ads_enabled": client.startswith("ca-pub-") and slot.isdigit(),
        "ad_placement": "public_learning_pages_only",
        "sponsor_configured": bool(os.getenv("JARVIS_SPONSOR_NAME", "").strip() and os.getenv("JARVIS_SPONSOR_URL", "").strip().startswith("https://")) ,
        "affiliate_program_configured": bool(os.getenv("JARVIS_AFFILIATE_NAME", "").strip() and os.getenv("JARVIS_AFFILIATE_URL", "").strip().startswith("https://") and os.getenv("JARVIS_AFFILIATE_DISCLOSURE", "").strip()),
        "note": "Advertising requires publisher approval and valid ad-unit IDs. No ads are rendered in private dashboards or assistant chats."
    })


@router.get("/robots.txt", response_class=PlainTextResponse)
def robots_txt():
    return PlainTextResponse(
        "User-agent: *\nAllow: /learn\nDisallow: /api/\n"
        "Sitemap: https://jarvis-enterprises-web.onrender.com/sitemap.xml\n"
    )


@router.get("/sitemap.xml")
def sitemap_xml():
    urls = ["https://jarvis-enterprises-web.onrender.com/learn"] + [
        "https://jarvis-enterprises-web.onrender.com/learn/" + slug for slug in GUIDES
    ]
    body = '<?xml version="1.0" encoding="UTF-8"?>' + '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
    body += "".join("<url><loc>" + html.escape(url) + "</loc></url>" for url in urls)
    body += "</urlset>"
    return Response(content=body, media_type="application/xml")


@router.get("/api/v1/monetization/admin/overview")
def owner_revenue_overview(request: FastAPIRequest):
    user = _current_user(request)
    if not user.get("is_owner"):
        raise HTTPException(status_code=403, detail="Owner access is required")
    plan_prices = {"standard": 1500, "premium": 2500, "insane": 3500}
    with _db() as conn:
        plan_rows = conn.execute(
            """SELECT plan,count(*) FROM app_billing_accounts
               WHERE status IN ('active','trialing')
               GROUP BY plan"""
        ).fetchall()
        referral = conn.execute(
            """SELECT COALESCE(sum(commission_amount_cents) FILTER (WHERE status IN ('pending','approved')),0),
                      COALESCE(sum(commission_amount_cents) FILTER (WHERE status='paid'),0)
               FROM app_referral_commissions"""
        ).fetchone()
    counts = {str(plan): int(count) for plan, count in plan_rows}
    active = sum(counts.values())
    estimated_mrr = sum(plan_prices.get(plan, 0) * count for plan, count in counts.items())
    return {
        "ok": True,
        "active_paid_subscriptions": active,
        "plan_counts": counts,
        "estimated_gross_mrr_cents": estimated_mrr,
        "estimated_gross_mrr_usd": round(estimated_mrr / 100.0, 2),
        "referral_commissions_pending_cents": int(referral[0] or 0),
        "referral_commissions_paid_cents": int(referral[1] or 0),
        "adsense_connected": bool(os.getenv("ADSENSE_CLIENT_ID", "").strip() and os.getenv("ADSENSE_LEARN_SLOT", "").strip()),
        "sponsor_configured": bool(os.getenv("JARVIS_SPONSOR_NAME", "").strip() and os.getenv("JARVIS_SPONSOR_URL", "").strip().startswith("https://")),
        "affiliate_program_configured": bool(os.getenv("JARVIS_AFFILIATE_NAME", "").strip() and os.getenv("JARVIS_AFFILIATE_URL", "").strip().startswith("https://") and os.getenv("JARVIS_AFFILIATE_DISCLOSURE", "").strip()),
        "adsense_revenue_reporting_connected": False,
        "note": "MRR is a gross estimate from active plan prices, not collected cash or net revenue. Ad revenue must be read from the publisher account."
    }
