# Routes package — all blueprints are imported here so app/__init__.py
# can register them in one place.
from flask import Blueprint

# Live Monitoring — secure multi-XLSX ZTE KPI ingestion
from . import live_monitoring_routes
live_monitoring = live_monitoring_routes.live_monitoring

# Auth — home, login, logout, dashboard, health, api/cities, api/sites
from . import auth_routes
auth = auth_routes.auth

# Dashboard — served by auth_routes (same blueprint)
# Productivity — /productivity, /city_level, /site_level
from . import productivity_routes
prod = productivity_routes.prod






# 2G Monitoring — /kpi_2g_monitoring (daily agg, 5 dimension tabs)
from . import kpi_2g_monitoring_routes
kpi2g_monitoring = kpi_2g_monitoring_routes.kpi2g_monitoring

# WPC 2G Monitoring
from . import wpc_2g_monitoring_routes
wpc_2g_monitoring = wpc_2g_monitoring_routes.wpc_2g_monitoring

from . import wpc_4g_monitoring_routes
wpc_4g_monitoring = wpc_4g_monitoring_routes.wpc_4g_monitoring

from . import wpc_5g_monitoring_routes
wpc_5g_monitoring = wpc_5g_monitoring_routes.wpc_5g_monitoring

# 4G Monitoring — /kpi_4g_monitoring (import before dashboards that depend on it)
from . import kpi_4g_monitoring_routes
kpi4g_monitoring = kpi_4g_monitoring_routes.kpi4g_monitoring

# 5G Monitoring — /kpi_5g_monitoring (import before dashboards that depend on it)
from . import kpi_5g_monitoring_routes
kpi5g_monitoring = kpi_5g_monitoring_routes.kpi5g_monitoring

# Dashboard 4G — /dashboard_4g
from . import dashboard_4g_routes
dashboard_4g = dashboard_4g_routes.dashboard_4g

# Dashboard 4G PowerPoint export — /api/dashboard_4g/export-pptx
from . import dashboard_pptx_routes
dashboard_pptx = dashboard_pptx_routes.dashboard_pptx

# Dashboard 2G — /dashboard_2g
from . import dashboard_2g_routes
dashboard_2g = dashboard_2g_routes.dashboard_2g

# Dashboard 5G — /dashboard_5g
from . import dashboard_5g_routes
dashboard_5g = dashboard_5g_routes.dashboard_5g








# TA 4G New — /ta_4g_new
from . import ta_4g_new_routes
ta4g_new = ta_4g_new_routes.ta4g_new

# TA 5G — /ta_5g
from . import ta_5g_routes
ta5g = ta_5g_routes.ta5g





# Coverage Simulation — /coverage_simulation
from . import coverage_routes
coverage = coverage_routes.coverage

# Okumura-Hata Model — /okumura_hata
from . import okumura_hata_routes
okumura_hata = okumura_hata_routes.okumura_hata

# NetTilt 3D — /nettilt3d
from . import nettilt3d_routes
nettilt3d = nettilt3d_routes.nettilt3d

# Admin — /admin/users, /admin/users/login_logs
from . import admin_routes
admin_bp = admin_routes.admin_bp

# PL Monitoring — /pl_monitoring
from . import pl_monitoring_routes
pl_monitoring = pl_monitoring_routes.pl_monitoring

# Optim 4G
from . import optim_4g_routes
optim_4g = optim_4g_routes.optim_4g

# Unbalance PRB — /unbalance_prb
from . import unbalance_prb_routes
unbalance_prb = unbalance_prb_routes.unbalance_prb

# Sites DB — /database/sites_db
from . import sites_db_routes
sites_db_bp = sites_db_routes.sites_db_bp

# Query Database — /database/query (read-only SQL console, admin only)
from . import query_db_routes
query_db_bp = query_db_routes.query_db_bp

# SOW Crowdsource — /sow/crowdsource
from . import sow_routes
sow = sow_routes.sow

# CEI Dashboard — /sow/cei
from . import cei_routes
cei = cei_routes.cei

# RHI Dashboard — /sow/rhi
from . import rhi_routes
rhi = rhi_routes.rhi

# Redcov Dashboard — /sow/redcov
from . import redcov_routes
redcov = redcov_routes.redcov

# RAN Capacity Dashboard — /sow/ran_capacity
from . import ran_capacity_routes
ran_capacity = ran_capacity_routes.ran_capacity

# Crowdsource FB Share — PowerPoint export (/export/sow/fb-share-pptx)
from . import fb_pptx_routes
fb_pptx = fb_pptx_routes.fb_pptx

# OKR Healthy Site — /okr/healthy_site
from . import healthy_site_routes
healthy_site = healthy_site_routes.healthy_site



