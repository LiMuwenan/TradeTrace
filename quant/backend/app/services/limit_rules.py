# -*- coding: utf-8 -*-
"""涨跌停限幅口径：按板块的限幅与容差，筛选与回测共用同一组常量。"""
from __future__ import annotations

# 涨跌停按板块限幅判断，容差留给「刚好贴板」的四舍五入（单位：百分点）
LIMIT_TOLERANCE = 0.05
LIMIT_MAIN = 10.0
LIMIT_GROWTH = 20.0
LIMIT_BJ = 30.0
