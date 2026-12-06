from datetime import timedelta

from flask import Blueprint, g, jsonify

from khata_app.db import get_db
from khata_app.security import login_required, shop_open_required
from khata_app.utils import karachi_now

analytics_bp = Blueprint("analytics", __name__, url_prefix="/api/analytics")


def _day_metrics(db, shop_id: int, date_str: str) -> dict:
    """Compute exact whole-paisa sales and ledger metrics for a single PKT date."""
    pay_row = db.execute(
        """
        SELECT
            COALESCE(SUM(CASE WHEN e.direction = 'LENA' THEN pay.amount_paisa ELSE 0 END), 0) AS sales_paisa,
            COALESCE(SUM(CASE WHEN e.direction = 'LENA' AND e.mode = 'Cash' THEN pay.amount_paisa ELSE 0 END), 0) AS cash_sales_paisa,
            COALESCE(SUM(CASE WHEN e.direction = 'LENA' AND e.mode = 'Udhar' THEN pay.amount_paisa ELSE 0 END), 0) AS udhar_collected_paisa,
            COALESCE(SUM(CASE WHEN e.direction = 'DENA' THEN pay.amount_paisa ELSE 0 END), 0) AS payments_paid_paisa
        FROM payments pay
        JOIN entries e ON e.id = pay.entry_id AND e.shop_id = pay.shop_id
        WHERE pay.shop_id = ? AND pay.is_deleted = 0 AND e.is_deleted = 0 AND pay.payment_date = ?
        """,
        (shop_id, date_str),
    ).fetchone()

    entry_row = db.execute(
        """
        SELECT
            COUNT(*) AS entries_count,
            COALESCE(SUM(CASE WHEN direction = 'LENA' AND mode = 'Udhar' THEN amount_paisa ELSE 0 END), 0) AS udhar_given_paisa,
            COALESCE(SUM(CASE WHEN direction = 'DENA' THEN amount_paisa ELSE 0 END), 0) AS dena_added_paisa
        FROM entries
        WHERE shop_id = ? AND is_deleted = 0 AND entry_date = ?
        """,
        (shop_id, date_str),
    ).fetchone()

    return {
        "date": date_str,
        "sales_paisa": pay_row["sales_paisa"],
        "cash_sales_paisa": pay_row["cash_sales_paisa"],
        "udhar_collected_paisa": pay_row["udhar_collected_paisa"],
        "payments_paid_paisa": pay_row["payments_paid_paisa"],
        "udhar_given_paisa": entry_row["udhar_given_paisa"],
        "dena_added_paisa": entry_row["dena_added_paisa"],
        "entries_count": entry_row["entries_count"],
    }


@analytics_bp.get("/overview")
@login_required
@shop_open_required
def analytics_overview():
    """
    Return Today (PKT) sales, Yesterday vs Today comparison, net difference,
    and a 7-day PKT sales chart series.
    """
    now_pkt = karachi_now()
    today_str = now_pkt.strftime("%Y-%m-%d")
    yesterday_str = (now_pkt - timedelta(days=1)).strftime("%Y-%m-%d")

    db = get_db()
    today_data = _day_metrics(db, g.shop_id, today_str)
    yesterday_data = _day_metrics(db, g.shop_id, yesterday_str)
    net_diff_paisa = today_data["sales_paisa"] - yesterday_data["sales_paisa"]

    daily_series: list[dict] = []
    for offset in range(6, -1, -1):
        day_str = (now_pkt - timedelta(days=offset)).strftime("%Y-%m-%d")
        daily_series.append(_day_metrics(db, g.shop_id, day_str))

    return jsonify(
        {
            "karachi_today": today_str,
            "karachi_yesterday": yesterday_str,
            "today": today_data,
            "yesterday": yesterday_data,
            "net_difference_paisa": net_diff_paisa,
            "daily_series": daily_series,
        }
    )
