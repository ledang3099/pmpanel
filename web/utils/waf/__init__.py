# coding:utf-8
# ---------------------------------------------------------------------------------
# PM-Linux面板 网站防火墙(防火墙栏目)
# ---------------------------------------------------------------------------------
# Licensed under the Apache License 2.0. See LICENSE and NOTICE.
# ---------------------------------------------------------------------------------
"""Website firewall for OpenResty.

The modules in this package use only the Python standard library so that the
unit tests can load them without the panel environment. Panel specific calls
(operation log, site list, OpenResty reload) are injected by
``web/admin/waf/__init__.py`` and ``panel_task.py``.
"""
