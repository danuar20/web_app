"""5G Monitoring Routes — /kpi_5g_monitoring"""
from flask import Blueprint, render_template, request, session, make_response, flash, jsonify
from app import cache
from app.db.db_webapp import get_postgres_connection
from ._utils import (login_required, _no_cache, db_query,
                    remember_view, recall_view, RESULT_CACHE_TTL)
from datetime import datetime, timedelta
import psycopg2
import psycopg2.errors
import traceback

kpi5g_monitoring = Blueprint("kpi5g_monitoring", __name__)

import re


def _parse_hour(val, default="00"):
    """Validate an hour value ('00'..'23'); fall back to default."""
    if val is None or val == "":
        return default
    try:
        h = int(str(val).strip().split(":")[0])
        if 0 <= h <= 23:
            return f"{h:02d}"
    except (ValueError, TypeError):
        pass
    return default


def _build_hour_bounds(from_date, to_date, from_hour="00", to_hour="23"):
    """Build inclusive timestamp bounds for datehour queries:
    from_ts = 'YYYY-MM-DD HH:00:00', to_ts = 'YYYY-MM-DD HH:59:59'.
    """
    fh = _parse_hour(from_hour, "00")
    th = _parse_hour(to_hour, "23")
    return f"{from_date} {fh}:00:00", f"{to_date} {th}:59:59"


BAND_SQL_EXPR = """CASE RIGHT(SPLIT_PART(cellid::text, '.', 1), 1)
    WHEN '1' THEN 'NR1800'
    WHEN '2' THEN 'NR900'
    WHEN '3' THEN 'NR2100'
    WHEN '4' THEN 'NR2300'
    WHEN '5' THEN 'NR2300'
    WHEN '6' THEN 'NR2600'
    WHEN '7' THEN 'NR700'
    ELSE 'Unknown'
END"""


def extract_sector_code(cell_du_name, siteid=""):
    """Extract two-letter sector/band code from NRPhysicalCellDU Name.
    E.g. 'C_JAP050IP1_AirportSentani_IP01' -> 'IP'
         'C_JAP028TP1_AirportSentani2_TP02' -> 'TP'
    """
    if not cell_du_name:
        return ""
    cn = str(cell_du_name).strip()
    m = re.search(r'_([A-Za-z]{2})\d+$', cn)
    if m:
        return m.group(1).upper()
    if siteid:
        m = re.search(re.escape(str(siteid)) + r'([A-Za-z]{2})\d', cn, re.IGNORECASE)
        if m:
            return m.group(1).upper()
    m = re.search(r'[A-Za-z]{3}\d{3}([A-Za-z]{2})', cn)
    if m:
        return m.group(1).upper()
    return ""


# ── KPI Definitions ─────────────────────────────────────────────────────────────
# (chart_id, label, unit, y_min, y_max, sql_expr, is_lower_better)
ALL_KPI_DEFS = [
    ("payloadChart", "Payload", "GB", None, None, 'ROUND((SUM("5g_payload_mb") / 1024.0)::numeric, 3)', False),
    ("dlPayloadChart", "DL Payload", "GB", None, None, 'ROUND((SUM(payload_dl_mbyte_xhj) / 1024.0)::numeric, 3)', False),
    ("ulPayloadChart", "UL Payload", "GB", None, None, 'ROUND((SUM(payload_ul_mbyte_xhj) / 1024.0)::numeric, 3)', False),
    ("availChart", "Availability", "%", None, None, 'CASE WHEN SUM(denum_availability_xhj) > 0 THEN ROUND((SUM(num_availability_xhj) / SUM(denum_availability_xhj) * 100.0)::numeric, 2) ELSE NULL END', False),
    ("rrcChart", "Max RRC User", "Users", None, None, 'SUM(max_rrc_user_number_xhj)', False),
    ("activeUserChart", "NR Active User", "Users", None, None, 'SUM(nr_active_user_number)', False),
    ("accessibilityChart", "NR Accessibility", "%", None, None, 'CASE WHEN SUM(number_of_sn_add_requests) > 0 THEN ROUND((SUM(num_sn_setup_success_rate_xhj) / SUM(number_of_sn_add_requests) * 100.0)::numeric, 2) ELSE NULL END', False),
    ("retainabilityChart", "NR Retainability", "%", None, None, 'CASE WHEN SUM(denum_nr_retainability_xhj) > 0 THEN ROUND((100.0 - (SUM(num_nr_retainability_xhj) / SUM(denum_nr_retainability_xhj) * 100.0))::numeric, 2) ELSE NULL END', False),
    ("mobilityChart", "NR Mobility SR", "%", None, None, 'CASE WHEN SUM(nr_mobility_success_rate_denum) > 0 THEN ROUND((SUM(nr_mobility_success_rate_num) / SUM(nr_mobility_success_rate_denum) * 100.0)::numeric, 2) ELSE NULL END', False),
    ("intraHoChart", "Intra HO SR", "%", None, None, 'CASE WHEN SUM(denum_intra_handover_success_rate_xhj) > 0 THEN ROUND((SUM(num_intra_handover_success_rate_xhj) / SUM(denum_intra_handover_success_rate_xhj) * 100.0)::numeric, 2) ELSE NULL END', False),
    ("interHoChart", "Inter HO SR", "%", None, None, 'CASE WHEN SUM(denum_inter_handover_success_rate_xhj) > 0 THEN ROUND((SUM(num_inter_handover_success_rate_xhj) / SUM(denum_inter_handover_success_rate_xhj) * 100.0)::numeric, 2) ELSE NULL END', False),
    ("dlPrbChart", "DL PRB", "%", None, None, 'CASE WHEN SUM(denum_prb_utilization_dl_xhj) > 0 THEN ROUND((SUM(num_prb_utilization_dl_xhj) / SUM(denum_prb_utilization_dl_xhj) * 100.0)::numeric, 2) ELSE NULL END', False),
    ("ulPrbChart", "UL PRB", "%", None, None, 'CASE WHEN SUM(denum_prb_utilization_ul_xhj) > 0 THEN ROUND((SUM(num_prb_utilization_ul_xhj) / SUM(denum_prb_utilization_ul_xhj) * 100.0)::numeric, 2) ELSE NULL END', False),
    ("cellDlThpChart", "Cell DL Thp", "Mbps", None, None, 'ROUND((AVG(cell_throughput_dl_xhj))::numeric, 2)', False),
    ("cellUlThpChart", "Cell UL Thp", "Mbps", None, None, 'ROUND((AVG(cell_throughput_ul_xhj) )::numeric, 2)', False),
    ("dlThpChart", "User DL Thp", "Mbps", None, None, 'CASE WHEN SUM(denum_user_throughput_dl_xhj) > 0 THEN ROUND((SUM(num_user_throughput_dl_xhj) / SUM(denum_user_throughput_dl_xhj) )::numeric, 2) ELSE NULL END', False),
    ("ulThpChart", "User UL Thp", "Mbps", None, None, 'CASE WHEN SUM(denum_user_throughput_ul_xhj) > 0 THEN ROUND((SUM(num_user_throughput_ul_xhj) / SUM(denum_user_throughput_ul_xhj) )::numeric, 2) ELSE NULL END', False),
    ("seChart", "SE", "", None, None, 'CASE WHEN SUM(spectrum_eff_bps_lw_denum) > 0 THEN ROUND((SUM(spectrum_eff_bps_lw_num) / SUM(spectrum_eff_bps_lw_denum))::numeric, 4) ELSE NULL END', False),
    ("cqiChart", "CQI", "", None, None, 'CASE WHEN SUM(denum_average_cqi_xhj) > 0 THEN ROUND((SUM(num_average_cqi_xhj) / SUM(denum_average_cqi_xhj))::numeric, 2) ELSE NULL END', False),
    ("ulIntChart", "UL Interference", "dBm", None, None, 'ROUND(AVG(avg_uplink_interference_xhj)::numeric, 2)', True),
    ("plChart", "Packet Loss", "%", None, None, 'CASE WHEN SUM(denum_packet_loss_xhj) > 0 THEN ROUND((SUM(num_packet_loss_xhj) / SUM(denum_packet_loss_xhj) * 100.0)::numeric, 2) ELSE NULL END', True),
    ("latDlChart", "Latency DL", "ms", None, None, 'CASE WHEN SUM(denum_latency_dl_xhj) > 0 THEN ROUND((SUM(num_latency_dl_xhj) / SUM(denum_latency_dl_xhj))::numeric, 2) ELSE NULL END', True),
    ("latUlChart", "Latency UL", "ms", None, None, 'CASE WHEN SUM(denum_latency_ul_xhj) > 0 THEN ROUND((SUM(num_latency_ul_xhj) / SUM(denum_latency_ul_xhj))::numeric, 2) ELSE NULL END', True),
]

DEFAULT_KPIS = [k[0] for k in ALL_KPI_DEFS]

# ── Main Page Route ─────────────────────────────────────────────────────────────
@kpi5g_monitoring.route("/kpi_5g_monitoring")
@login_required
def kpi_5g_monitoring():
    today = datetime.now().date()
    default_to = today.strftime("%Y-%m-%d")
    default_fr = (today - timedelta(days=29)).strftime("%Y-%m-%d")

    # Restore the last generated view when the page is opened from the sidebar
    # (bare URL, no query string) so the user does not have to regenerate.
    if not request.args:
        _saved = recall_view("kpi_5g_monitoring")
    else:
        _saved = {}

    from_date  = request.args.get("from_date", _saved.get("from_date", ""))
    to_date    = request.args.get("to_date",   _saved.get("to_date", ""))
    from_hour  = _parse_hour(request.args.get("from_hour", _saved.get("from_hour", "00")), "00")
    to_hour    = _parse_hour(request.args.get("to_hour",   _saved.get("to_hour",   "23")), "23")
    submitted  = request.args.get("submitted", "1" if _saved else "0") == "1"
    sel_kpis   = request.args.getlist("kpi") or list(_saved.get("kpis") or [])

    if not sel_kpis:
        sel_kpis = [k[0] for k in ALL_KPI_DEFS]

    kpi_defs = [k for k in ALL_KPI_DEFS if k[0] in sel_kpis]

    chart_labels      = []
    regional_data     = {}
    regional_band_data = {}
    regional_band_dims = []
    nop_data          = {}
    city_data         = {}
    subnet_data       = {}
    site_data         = {}
    
    nsa_city_map      = {} 
    city_subnet_map   = {}
    subnet_city_map   = {}
    city_site_map     = {} 
    subnet_site_map   = {}
    
    nop_dims_set      = set()
    city_dims_set     = set()
    subnet_dims_set   = set()
    site_dims_set     = set()
    
    last_update       = None
    query_done        = False

    cache_key = None
    if submitted and from_date and to_date and kpi_defs:
        kpi_names = "-".join(sorted([k[0] for k in kpi_defs]))
        cache_key = f"5g_mon_data_v1_{from_date}_{to_date}_{kpi_names}"

    cached_data = cache.get(cache_key) if cache_key else None

    if cached_data:
        (chart_labels, regional_data, regional_band_dims, regional_band_data,
         nop_data, city_data, subnet_data, site_data,
         nsa_city_map, city_subnet_map, subnet_city_map, city_site_map, subnet_site_map,
         nop_dims_set, city_dims_set, subnet_dims_set, site_dims_set,
         last_update, query_done) = cached_data
    elif submitted and from_date and to_date and kpi_defs:
        conn = None
        cur  = None
        try:
            with db_query() as (conn, cur):
                cur.execute("SET work_mem = '1GB'")
                cur.execute("SET jit = off")

                try:
                    cur.execute('SELECT MAX(datehour::date) FROM "5g_kpi_zte"')
                    raw = cur.fetchone()
                    last_update = raw[0].strftime('%Y-%m-%d') if raw and raw[0] else None
                except Exception:
                    last_update = None

                kpi_selects = ",\n            ".join([f"{k[5]} AS {k[0]}" for k in kpi_defs])
            
                sql = f"""
                
                    SELECT
                        datehour::date AS day,
                        GROUPING(nsa) as g_nsa,
                        GROUPING(city) as g_city,
                        GROUPING(subnetwork_name) as g_subnet,
                        1 as g_site,
                        COALESCE(nsa, 'Unknown') as nsa,
                        COALESCE(city, 'Unknown') as city,
                        COALESCE(subnetwork_name, 'Unknown') as subnet,
                        'Unknown' as siteid,

                        {kpi_selects}
                    FROM "5g_kpi_zte"
                    WHERE datehour::date >= %s::date AND datehour::date <= %s::date
                    GROUP BY GROUPING SETS (
                        (datehour::date),
                        (datehour::date, nsa),
                        (datehour::date, nsa, city),
                        (datehour::date, subnetwork_name),
                        (datehour::date, subnetwork_name, city)
                    )
                """
            
                cur.execute("SET work_mem = '1GB'")
                cur.execute(sql, [from_date, to_date])
                rows = cur.fetchall()
                cur.execute("RESET work_mem")
            
                days_set = set()
            
                temp_regional = {k[0]: {} for k in kpi_defs}
                temp_nop      = {k[0]: {} for k in kpi_defs}
                temp_city     = {k[0]: {} for k in kpi_defs}
                temp_subnet   = {k[0]: {} for k in kpi_defs}
            
                for row in rows:
                    day_str = row[0].strftime("%Y-%m-%d") if row[0] else ""
                    days_set.add(day_str)
                
                    g_nsa, g_city, g_subnet, g_site = row[1], row[2], row[3], row[4]
                    nsa, city, subnet, siteid = row[5], row[6], row[7], row[8]
                
                    kpi_vals = {}
                    for idx, k in enumerate(kpi_defs):
                        v = row[9 + idx]
                        kpi_vals[k[0]] = round(float(v), 2) if v is not None else None

                    # Regional (g_nsa=1, g_city=1, g_site=1)
                    if g_nsa == 1 and g_city == 1 and g_site == 1 and g_subnet == 1:
                        dim_val = "Regional"
                        for k in kpi_defs:
                            if dim_val not in temp_regional[k[0]]:
                                temp_regional[k[0]][dim_val] = {}
                            temp_regional[k[0]][dim_val][day_str] = kpi_vals[k[0]]
                        
                    # NOP (g_nsa=0, g_city=1, g_site=1)
                    elif g_nsa == 0 and g_city == 1 and g_site == 1 and g_subnet == 1:
                        dim_val = nsa
                        nop_dims_set.add(dim_val)
                        for k in kpi_defs:
                            if dim_val not in temp_nop[k[0]]:
                                temp_nop[k[0]][dim_val] = {}
                            temp_nop[k[0]][dim_val][day_str] = kpi_vals[k[0]]
                        
                    # City (g_nsa=0, g_city=0, g_site=1, g_subnet=1)
                    elif g_nsa == 0 and g_city == 0 and g_site == 1 and g_subnet == 1:
                        dim_val = city
                        city_dims_set.add(dim_val)
                        if nsa not in nsa_city_map: nsa_city_map[nsa] = set()
                        nsa_city_map[nsa].add(city)
                        for k in kpi_defs:
                            if dim_val not in temp_city[k[0]]:
                                temp_city[k[0]][dim_val] = {}
                            temp_city[k[0]][dim_val][day_str] = kpi_vals[k[0]]
                        
                    # Subnet (g_nsa=1, g_city=1, g_site=1, g_subnet=0)
                    elif g_nsa == 1 and g_city == 1 and g_site == 1 and g_subnet == 0:
                        dim_val = subnet
                        subnet_dims_set.add(dim_val)
                        for k in kpi_defs:
                            if dim_val not in temp_subnet[k[0]]:
                                temp_subnet[k[0]][dim_val] = {}
                            temp_subnet[k[0]][dim_val][day_str] = kpi_vals[k[0]]
                        
                    # Subnet Split by City (g_nsa=1, g_city=0, g_site=1, g_subnet=0)
                    elif g_nsa == 1 and g_city == 0 and g_site == 1 and g_subnet == 0:
                        dim_val = f"{subnet}|{city}"
                        subnet_dims_set.add(dim_val)
                        for k in kpi_defs:
                            if dim_val not in temp_subnet[k[0]]:
                                temp_subnet[k[0]][dim_val] = {}
                            temp_subnet[k[0]][dim_val][day_str] = kpi_vals[k[0]]
                        
                chart_labels = sorted(days_set)
            
                def align_data(temp_dict, dims):
                    res = {}
                    for k_id, dim_dict in temp_dict.items():
                        res[k_id] = {}
                        for dim in dims:
                            res[k_id][dim] = [dim_dict.get(dim, {}).get(d) for d in chart_labels]
                    return res
            
                regional_data = align_data(temp_regional, ["Regional"])
                nop_data      = align_data(temp_nop, sorted(nop_dims_set))
                city_data     = align_data(temp_city, sorted(city_dims_set))
                subnet_data   = align_data(temp_subnet, sorted(subnet_dims_set))

                # Regional Band Level Data
                sql_reg_band = f"""
                    SELECT 
                        TO_CHAR(datehour::date, 'YYYY-MM-DD') as dt_label,
                        {BAND_SQL_EXPR} as band,
                        {kpi_selects}
                    FROM "5g_kpi_zte"
                    WHERE datehour::date >= %s::date AND datehour::date <= %s::date
                      AND {BAND_SQL_EXPR} != 'Unknown'
                    GROUP BY datehour::date, dt_label, band
                    ORDER BY datehour::date, band
                """
                cur.execute(sql_reg_band, [from_date, to_date])
                reg_band_rows = cur.fetchall()

                temp_regional_band = {k[0]: {} for k in kpi_defs}
                reg_bands_set = set()
                for r in reg_band_rows:
                    dt_label = r[0]
                    band = r[1]
                    reg_bands_set.add(band)
                    for idx, k in enumerate(kpi_defs):
                        val = r[2 + idx]
                        if band not in temp_regional_band[k[0]]:
                            temp_regional_band[k[0]][band] = {}
                        temp_regional_band[k[0]][band][dt_label] = round(float(val), 2) if val is not None else None

                regional_band_dims = sorted(list(reg_bands_set), key=lambda x: (len(x), x))
                regional_band_data = align_data(temp_regional_band, regional_band_dims)

                cur.execute("""
                    SELECT city, subnetwork_name, siteid 
                    FROM "5g_kpi_zte" 
                    WHERE datehour::date >= %s::date AND datehour::date <= %s::date
                      AND siteid IS NOT NULL AND siteid != '' AND siteid != 'Unknown'
                    GROUP BY city, subnetwork_name, siteid
                """, [from_date, to_date])
            
                for r in cur.fetchall():
                    c, sub, s = r[0], r[1], r[2]
                    if c not in city_site_map: city_site_map[c] = set()
                    city_site_map[c].add(s)
                
                    if c not in city_subnet_map: city_subnet_map[c] = set()
                    if sub: city_subnet_map[c].add(sub)
                
                    if sub:
                        if sub not in subnet_site_map: subnet_site_map[sub] = set()
                        subnet_site_map[sub].add(s)
                    
                        if sub not in subnet_city_map: subnet_city_map[sub] = set()
                        subnet_city_map[sub].add(c)

                query_done = True

                if cache_key:
                    cache.set(cache_key, (
                        chart_labels, regional_data, regional_band_dims, regional_band_data,
                        nop_data, city_data, subnet_data, site_data,
                        nsa_city_map, city_subnet_map, subnet_city_map, city_site_map, subnet_site_map,
                        nop_dims_set, city_dims_set, subnet_dims_set, site_dims_set,
                        last_update, query_done
                    ), timeout=RESULT_CACHE_TTL)
        except psycopg2.OperationalError:
            flash("Database connection failed. Please try again.", "warning")
        except psycopg2.errors.QueryCanceled:
            flash("Query timed out. Try a shorter date range or fewer KPIs.", "warning")
        except psycopg2.errors.ConnectionDoesNotExist:
            flash("Database server unreachable. Please try again later.", "warning")
        except Exception as e:
            flash(f"Error: {str(e)}", "danger")

    nsa_city_map_list = {k: sorted(v) for k, v in nsa_city_map.items()}
    city_subnet_map_list = {k: sorted(v) for k, v in city_subnet_map.items()}
    subnet_city_map_list = {k: sorted(v) for k, v in subnet_city_map.items() if k}
    city_site_map_list = {k: sorted(v) for k, v in city_site_map.items()}
    subnet_site_map_list = {k: sorted(v) for k, v in subnet_site_map.items()}

    if query_done:
        remember_view("kpi_5g_monitoring", from_date=from_date, to_date=to_date,
                      from_hour=from_hour, to_hour=to_hour,
                      kpis=sel_kpis, submitted=True)

    sess_id = session.get("session_id") or f"user_{session.get('username')}"
    saved_ui_state = cache.get(f"sess_state:{sess_id}:5g") or {}

    return _no_cache(make_response(render_template(
        "kpi_5g_monitoring.html",
        saved_ui_state=saved_ui_state,
        username=session.get("username", "User"),
        from_date=from_date or default_fr,
        to_date=to_date or default_to,
        from_hour=from_hour,
        to_hour=to_hour,
        default_fr=default_fr,
        default_to=default_to,
        sel_kpis=sel_kpis,
        all_kpis=ALL_KPI_DEFS,
        kpi_defs=[(k[0], k[1], k[2], k[3], k[4], k[5]) for k in kpi_defs],
        chart_labels=chart_labels,
        regional_dims=["Regional"],
        regional_data=regional_data,
        regional_band_dims=regional_band_dims,
        regional_band_data=regional_band_data,
        nop_dims=sorted(nop_dims_set),
        nop_data=nop_data,
        city_dims=sorted(city_dims_set),
        city_data=city_data,
        subnet_dims=sorted(subnet_dims_set),
        subnet_data=subnet_data,
        site_dims=[],
        site_data={},
        nsa_city_map=nsa_city_map_list,
        city_subnet_map=city_subnet_map_list,
        subnet_city_map=subnet_city_map_list,
        city_site_map=city_site_map_list,
        subnet_site_map=subnet_site_map_list,
        last_update=last_update,
        query_done=query_done,
    )))

@kpi5g_monitoring.route("/api/kpi_5g_monitoring/hourly", methods=["POST"])
@login_required
def api_kpi_5g_monitoring_hourly():
    data = request.get_json()
    from_date = data.get("from_date")
    to_date = data.get("to_date")
    from_hour = _parse_hour(data.get("from_hour"), "00")
    to_hour = _parse_hour(data.get("to_hour"), "23")
    tab = data.get("tab") 
    entities = data.get("entities", [])
    kpi_ids = data.get("kpis", [])
    granularity = data.get("granularity", "hourly")
    level = data.get("level", "total")
    
    if not all([from_date, to_date, tab, kpi_ids]):
        return jsonify({"error": "Missing parameters"}), 400
        
    kpi_defs = [k for k in ALL_KPI_DEFS if k[0] in kpi_ids]
    if not kpi_defs:
        return jsonify({"error": "Invalid KPIs"}), 400
        
    conn = None
    cur = None
    try:
        with db_query() as (conn, cur):
            cur.execute("SET work_mem = '1GB'")
            cur.execute("SET jit = off")
        
            kpi_selects = ",\n            ".join([f"{k[5]} AS {k[0]}" for k in kpi_defs])
        
            if tab == "regional":
                group_col = "'Regional'"
                where_clause = ""
                entity_params = []
            elif tab == "nop":
                group_col = "nsa"
                where_clause = "AND nsa = ANY(%s)"
                entity_params = [entities]
            elif tab == "city":
                group_col = "city"
                where_clause = "AND city = ANY(%s)"
                entity_params = [entities]
            elif tab == "subnet":
                group_col = "subnetwork_name"
                where_clause = "AND subnetwork_name = ANY(%s)"
                entity_params = [entities]
            elif tab == "site":
                group_col = "siteid"
                where_clause = "AND siteid = ANY(%s)"
                entity_params = [entities]
            else:
                return jsonify({"error": "Invalid tab"}), 400
            
            if granularity == 'hourly':
                date_col = "TO_CHAR(datehour, 'YYYY-MM-DD HH24:MI')"
                group_by_base = "datehour, dt_label"
                order_by_base = "datehour"
                from_ts, to_ts = _build_hour_bounds(from_date, to_date, from_hour, to_hour)
                date_where = "datehour >= %s::timestamp AND datehour <= %s::timestamp"
                params = [from_ts, to_ts] + entity_params
            else:
                date_col = "TO_CHAR(datehour::date, 'YYYY-MM-DD')"
                group_by_base = "datehour::date, dt_label"
                order_by_base = "datehour::date"
                date_where = "datehour::date >= %s::date AND datehour::date <= %s::date"
                params = [from_date, to_date] + entity_params

            if level == "band":
                if tab == "regional":
                    sql = f"""
                        SELECT 
                            {date_col} as dt_label,
                            {BAND_SQL_EXPR} as band,
                            {kpi_selects}
                        FROM "5g_kpi_zte"
                        WHERE {date_where}
                          AND {BAND_SQL_EXPR} != 'Unknown'
                        GROUP BY {group_by_base}, band
                        ORDER BY {order_by_base}, band
                    """
                else:
                    sql = f"""
                        SELECT 
                            {date_col} as dt_label,
                            {group_col} as entity,
                            {BAND_SQL_EXPR} as band,
                            {kpi_selects}
                        FROM "5g_kpi_zte"
                        WHERE {date_where}
                          {where_clause}
                          AND {BAND_SQL_EXPR} != 'Unknown'
                        GROUP BY {group_by_base}, entity, band
                        ORDER BY {order_by_base}, entity, band
                    """
                cur.execute(sql, params)
                rows = cur.fetchall()

                labels_set = set()
                raw_map = {}
                dim_set = set()

                for r in rows:
                    dt_label = r[0]
                    labels_set.add(dt_label)
                    if tab == "regional":
                        dim = r[1]
                        kpi_vals = r[2:]
                    else:
                        entity = r[1]
                        band = r[2]
                        dim = f"{entity} | {band}"
                        kpi_vals = r[3:]

                    dim_set.add(dim)
                    if dt_label not in raw_map: raw_map[dt_label] = {}
                    if dim not in raw_map[dt_label]: raw_map[dt_label][dim] = {}

                    for idx, k in enumerate(kpi_defs):
                        val = kpi_vals[idx]
                        raw_map[dt_label][dim][k[0]] = round(float(val), 2) if val is not None else None

                labels = sorted(list(labels_set))
                all_legends = sorted(list(dim_set), key=lambda x: (x.split('|')[0], len(x), x))

                res_data = {}
                for k in kpi_defs:
                    res_data[k[0]] = {}
                    for dim in all_legends:
                        res_data[k[0]][dim] = [raw_map.get(dt, {}).get(dim, {}).get(k[0], None) for dt in labels]

                return jsonify({
                    "labels": labels,
                    "data": res_data,
                    "legends": all_legends
                })
            else:
                sql = f"""
                    SELECT 
                        {date_col} as dt_label,
                        {group_col} as dimension,
                        {kpi_selects}
                    FROM "5g_kpi_zte"
                    WHERE {date_where}
                      {where_clause}
                    GROUP BY {group_by_base}, dimension
                    ORDER BY {order_by_base}
                """
            
                cur.execute(sql, params)
                rows = cur.fetchall()
            
                labels_set = set()
                raw_map = {} 
            
                for r in rows:
                    dt_label = r[0]
                    dim = r[1]
                    labels_set.add(dt_label)
                
                    if dt_label not in raw_map: raw_map[dt_label] = {}
                    if dim not in raw_map[dt_label]: raw_map[dt_label][dim] = {}
                
                    for idx, k in enumerate(kpi_defs):
                        val = r[2 + idx]
                        raw_map[dt_label][dim][k[0]] = round(float(val), 2) if val is not None else None
                    
                labels = sorted(list(labels_set))
            
                res_data = {}
                for k in kpi_defs:
                    res_data[k[0]] = {}
                    for dim in (['Regional'] if tab == 'regional' else entities):
                        res_data[k[0]][dim] = [raw_map.get(dt, {}).get(dim, {}).get(k[0], None) for dt in labels]
                    
                return jsonify({
                    "labels": labels,
                    "data": res_data,
                    "legends": (['Regional'] if tab == 'regional' else entities)
                })
        
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        if cur: cur.close()
        if conn: conn.close()

@kpi5g_monitoring.route('/api/kpi_5g_monitoring/site_cluster', methods=['POST'])
@login_required
def api_kpi_5g_monitoring_site_cluster():
    req = request.json
    from_date   = req.get('from_date')
    to_date     = req.get('to_date')
    from_hour   = _parse_hour(req.get('from_hour'), '00')
    to_hour     = _parse_hour(req.get('to_hour'), '23')
    sites       = req.get('sites', [])
    granularity = req.get('granularity', 'daily')
    sel_kpis    = req.get('kpis', [])
    level       = req.get('level', 'total')
    
    if not sites:
        return jsonify({'error': 'No sites selected'}), 400
        
    kpi_defs = [k for k in ALL_KPI_DEFS if k[0] in sel_kpis]
    if not kpi_defs:
        kpi_defs = ALL_KPI_DEFS

    conn = None
    cur  = None
    try:
        with db_query() as (conn, cur):
            cur.execute("SET work_mem = '1GB'")
            cur.execute("SET jit = off")
        
            kpi_selects = ",\n            ".join([f"{k[5]} AS {k[0]}" for k in kpi_defs])
        
            if granularity == 'hourly':
                date_col = "TO_CHAR(datehour, 'YYYY-MM-DD HH24:MI')"
                order_by = "datehour"
                group_by_base = "datehour, dt_label"
                from_ts, to_ts = _build_hour_bounds(from_date, to_date, from_hour, to_hour)
                date_where = "datehour >= %s::timestamp AND datehour <= %s::timestamp"
                params = [from_ts, to_ts, sites]
            else:
                date_col = "TO_CHAR(datehour::date, 'YYYY-MM-DD')"
                order_by = "datehour::date"
                group_by_base = "datehour::date, dt_label"
                date_where = "datehour::date >= %s::date AND datehour::date <= %s::date"
                params = [from_date, to_date, sites]

            if level == 'band':
                sql = f"""
                    SELECT 
                        {date_col} as dt_label,
                        {BAND_SQL_EXPR} as band,
                        {kpi_selects}
                    FROM "5g_kpi_zte"
                    WHERE {date_where}
                      AND siteid = ANY(%s)
                      AND {BAND_SQL_EXPR} != 'Unknown'
                    GROUP BY {group_by_base}, band
                    ORDER BY {order_by}, band
                """
                cur.execute(sql, params)
                rows = cur.fetchall()

                labels_set = set()
                raw_map = {}
                bands_set = set()

                for r in rows:
                    dt_label = r[0]
                    band = r[1]
                    labels_set.add(dt_label)
                    bands_set.add(band)
                    if dt_label not in raw_map: raw_map[dt_label] = {}
                    if band not in raw_map[dt_label]: raw_map[dt_label][band] = {}

                    for idx, k in enumerate(kpi_defs):
                        val = r[2 + idx]
                        raw_map[dt_label][band][k[0]] = round(float(val), 2) if val is not None else None

                labels = sorted(list(labels_set))
                all_legends = sorted(list(bands_set), key=lambda x: (len(x), x))

                res_data = {}
                for k in kpi_defs:
                    res_data[k[0]] = {}
                    for band in all_legends:
                        res_data[k[0]][band] = [raw_map.get(dt, {}).get(band, {}).get(k[0], None) for dt in labels]

                return jsonify({
                    'labels': labels,
                    'data': res_data,
                    'legends': all_legends
                })
            else:
                sql = f"""
                    SELECT 
                        {date_col} as dt_label,
                        {kpi_selects}
                    FROM "5g_kpi_zte"
                    WHERE {date_where}
                      AND siteid = ANY(%s)
                    GROUP BY {group_by_base}
                    ORDER BY {order_by}
                """
            
                cur.execute(sql, params)
                rows = cur.fetchall()
            
                labels_set = set()
                raw_map = {} 
            
                for r in rows:
                    dt_label = r[0]
                    labels_set.add(dt_label)
                    raw_map[dt_label] = {}
                
                    for idx, k in enumerate(kpi_defs):
                        val = r[1 + idx]
                        raw_map[dt_label][k[0]] = round(float(val), 2) if val is not None else None
                    
                labels = sorted(list(labels_set))
            
                res_data = {}
                for k in kpi_defs:
                    res_data[k[0]] = {}
                    res_data[k[0]]['Cluster'] = [raw_map.get(dt, {}).get(k[0], None) for dt in labels]
                    
                return jsonify({
                    'labels': labels,
                    'data': res_data,
                    'legends': ['Cluster']
                })
        
    except Exception as e:
        traceback.print_exc()
        return jsonify({'error': str(e)}), 500
    finally:
        if cur: cur.close()
        if conn: conn.close()

@kpi5g_monitoring.route('/api/kpi_5g_monitoring/sector_data', methods=['POST'])
@login_required
def api_kpi_5g_monitoring_sector_data():
    req = request.json
    from_date = req.get('from_date')
    to_date = req.get('to_date')
    from_hour = _parse_hour(req.get('from_hour'), '00')
    to_hour = _parse_hour(req.get('to_hour'), '23')
    sites = req.get('sites', [])
    sel_kpis = req.get('kpis', [])
    
    if not sites:
        return jsonify({'error': 'No sites selected'}), 400
        
    kpi_defs = [k for k in ALL_KPI_DEFS if k[0] in sel_kpis]
    if not kpi_defs:
        kpi_defs = ALL_KPI_DEFS

    conn = None
    cur = None
    try:
        with db_query() as (conn, cur):
            cur.execute("SET work_mem = '1GB'")
            cur.execute("SET jit = off")
        
            kpi_selects = ",\n            ".join([f"{k[5]} AS {k[0]}" for k in kpi_defs])
            from_ts, to_ts = _build_hour_bounds(from_date, to_date, from_hour, to_hour)
        
            sql_hourly = f'''
                SELECT 
                    TO_CHAR(datehour, 'YYYY-MM-DD HH24:MI') as dt_label,
                    siteid,
                    CASE
                        WHEN LENGTH(cellid::text) > 2 AND RIGHT(cellid::text, 1) = '5' THEN SUBSTRING(cellid::text FROM 2 FOR 1)
                        WHEN LENGTH(cellid::text) > 2 THEN LEFT(cellid::text, 2)
                        ELSE LEFT(cellid::text, 1)
                    END AS sector,
                    CASE RIGHT(cellid::text, 1)
                        WHEN '1' THEN 'NR1800'
                        WHEN '2' THEN 'NR900'
                        WHEN '3' THEN 'NR2100'
                        WHEN '4' THEN 'NR2300_1'
                        WHEN '5' THEN 'NR2300_2'
                        WHEN '6' THEN 'NR2600_1'
                        WHEN '7' THEN 'NR700'
                        ELSE 'Unknown'
                    END AS band,
                    cellid::text AS tech,
                    MAX(cell_du_name) AS cell_name,
                    {kpi_selects}
                FROM "5g_kpi_zte"
                WHERE datehour >= %s::timestamp AND datehour <= %s::timestamp
                  AND siteid = ANY(%s)
                GROUP BY datehour, siteid, cellid, sector, band, tech
                ORDER BY datehour
            '''
            cur.execute(sql_hourly, [from_ts, to_ts, sites])
            rows_hourly = cur.fetchall()
        
            sql_daily = f'''
                SELECT 
                    TO_CHAR(datehour::date, 'YYYY-MM-DD') as dt_label,
                    siteid,
                    CASE
                        WHEN LENGTH(cellid::text) > 2 AND RIGHT(cellid::text, 1) = '5' THEN SUBSTRING(cellid::text FROM 2 FOR 1)
                        WHEN LENGTH(cellid::text) > 2 THEN LEFT(cellid::text, 2)
                        ELSE LEFT(cellid::text, 1)
                    END AS sector,
                    CASE RIGHT(cellid::text, 1)
                        WHEN '1' THEN 'NR1800'
                        WHEN '2' THEN 'NR900'
                        WHEN '3' THEN 'NR2100'
                        WHEN '4' THEN 'NR2300_1'
                        WHEN '5' THEN 'NR2300_2'
                        WHEN '6' THEN 'NR2600_1'
                        WHEN '7' THEN 'NR700'
                        ELSE 'Unknown'
                    END AS band,
                    cellid::text AS tech,
                    MAX(cell_du_name) AS cell_name,
                    {kpi_selects}
                FROM "5g_kpi_zte"
                WHERE datehour >= %s::date AND datehour < (%s::date + interval '1 day')
                  AND siteid = ANY(%s)
                GROUP BY datehour::date, siteid, cellid, sector, band, tech
                ORDER BY datehour::date
            '''
            cur.execute(sql_daily, [from_date, to_date, sites])
            rows_daily = cur.fetchall()
        
            def process_rows(rows):
                labels_set = set()
                raw_map = {}

                # Resolve latest cell_name per (siteid, cellid) to prevent series splitting across rename events
                cell_meta = {}
                for r in rows:
                    s_id = r[1]
                    c_str = str(r[4] or "")
                    cn = r[5]
                    if cn:
                        cell_meta[(s_id, c_str)] = cn

                for r in rows:
                    dt_label = r[0]
                    siteid = r[1]
                    sector = r[2]
                    band = r[3]
                    tech = r[4]
                    cell_name = cell_meta.get((siteid, str(tech)), r[5])

                    code = extract_sector_code(cell_name, siteid)
                    sub_str = f" {code}" if code else ""
                    legend_name = f"{siteid} S{sector}|{band}{sub_str}-{tech}"

                    labels_set.add(dt_label)
                    if dt_label not in raw_map: raw_map[dt_label] = {}
                    if legend_name not in raw_map[dt_label]: raw_map[dt_label][legend_name] = {}

                    for idx, k in enumerate(kpi_defs):
                        val = r[6 + idx]
                        raw_map[dt_label][legend_name][k[0]] = round(float(val), 2) if val is not None else None
            
                labels = sorted(list(labels_set))
            
                all_legends = set()
                for dt in raw_map:
                    for leg in raw_map[dt]:
                        all_legends.add(leg)
                all_legends = sorted(list(all_legends))
            
                res_data = {}
                for k in kpi_defs:
                    res_data[k[0]] = {}
                    for leg in all_legends:
                        res_data[k[0]][leg] = [raw_map.get(dt, {}).get(leg, {}).get(k[0], None) for dt in labels]
                    
                return {"labels": labels, "data": res_data, "legends": all_legends}
            
            return jsonify({
                "hourly": process_rows(rows_hourly),
                "daily": process_rows(rows_daily)
            })
        
    except Exception as e:
        traceback.print_exc()
        return jsonify({'error': str(e)}), 500
    finally:
        if cur: cur.close()
        if conn: conn.close()
