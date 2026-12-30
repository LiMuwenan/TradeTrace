# -*- coding: utf-8 -*-
"""`back_factor` 对齐重算工具测试：只在 tmp_path 构造合成年度 Parquet，不碰真实行情目录。"""
from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from datetime import date, timedelta

from app import realign_back_factor as cli
from app.backtest.adjust import compute_adj_close
from app.services import factor_realign as realign_module
from app.services.factor_realign import (
    RealignError,
    format_report as format_realign_report,
    parse_years,
    realign_back_factors,
)
from app.storage.parquet_store import ParquetStore
from app.storage.schema import STORE_COLUMNS

BACKEND_ROOT = Path(__file__).resolve().parents[1]


def _bar(
    code: str,
    trade_date: str,
    close: float,
    preclose: float | None = None,
    *,
    tradestatus: int = 1,
    back_factor: float = 1.0,
    pct_chg: float | None = None,
) -> dict:
    if preclose is None:
        preclose = close
    if pct_chg is None:
        if np.isfinite(close) and np.isfinite(preclose) and preclose > 0:
            pct_chg = round((close / preclose - 1.0) * 100.0, 4)
        else:
            pct_chg = np.nan
    return {
        "date": trade_date,
        "code": code,
        "open": close,
        "high": close,
        "low": close,
        "close": close,
        "preclose": preclose,
        "volume": 1000.0,
        "amount": 100_000.0,
        "adjustflag": 3,
        "turn": 1.0,
        "tradestatus": tradestatus,
        "pctChg": pct_chg,
        "peTTM": 10.0,
        "pbMRQ": 1.0,
        "psTTM": 1.0,
        "pcfNcfTTM": 1.0,
        "isST": 0,
        "back_factor": back_factor,
    }


def _rows() -> dict[int, list[dict]]:
    """两年合成行情：换码因子拼接（302132）、10 送 10 + 停牌 + 现金分红、跨年与空收盘价异常。"""
    rows_2020 = [
        # 302132：2020-01-06 原始因子从 1.0 跳到 5.97（换码拼接断层）
        _bar("sz.302132", "2020-01-02", 10.0, 10.0, back_factor=1.0),
        _bar("sz.302132", "2020-01-03", 10.2, 10.0, back_factor=1.0),
        _bar("sz.302132", "2020-01-06", 10.1, 10.2, back_factor=5.97),
        _bar("sz.302132", "2020-01-07", 10.3, 10.1, back_factor=5.97),
        # sh.600000：10 送 10、停牌、现金分红除权（原始因子没跟上）
        _bar("sh.600000", "2020-01-02", 20.0, 20.0, back_factor=1.0),
        _bar("sh.600000", "2020-01-03", 20.0, 20.0, back_factor=1.0),
        _bar("sh.600000", "2020-01-06", 11.0, 10.0, back_factor=2.0),
        _bar("sh.600000", "2020-01-07", 11.0, 11.0, back_factor=2.0),
        _bar("sh.600000", "2020-01-08", 11.0, 11.0, tradestatus=0, pct_chg=0.0, back_factor=2.0),
        _bar("sh.600000", "2020-01-09", 11.0, 10.0, back_factor=2.0),
        _bar("sh.600000", "2020-01-10", 11.5, 11.0, back_factor=2.0),
    ]
    rows_2021 = [
        # 302132 延续 5.97 基准：必须接着 2020 的链走，不能按年重置锚点
        _bar("sz.302132", "2021-01-04", 10.2, 10.3, back_factor=5.97),
        _bar("sz.302132", "2021-01-05", 10.4, 10.2, back_factor=5.97),
        _bar("sz.302132", "2021-01-06", 10.5, 10.4, back_factor=5.97),
        # sh.600000：跨年连续 + 末尾空收盘价异常行
        _bar("sh.600000", "2021-01-04", 12.0, 11.5, back_factor=2.0),
        _bar("sh.600000", "2021-01-05", np.nan, 12.0, back_factor=2.0),
        # sz.001872：只在 2021 出现，首行原始因子 5.97
        _bar("sz.001872", "2021-01-04", 8.0, 8.0, back_factor=5.97),
        _bar("sz.001872", "2021-01-05", 8.4, 8.0, back_factor=5.97),
    ]
    return {2020: rows_2020, 2021: rows_2021}


def _write_market(parquet_dir: Path) -> None:
    store = ParquetStore(parquet_dir)
    for rows in _rows().values():
        store.merge(pd.DataFrame(rows, columns=STORE_COLUMNS))


def _next_weekday(day: date) -> date:
    following = day + timedelta(days=1)
    while following.weekday() >= 5:
        following += timedelta(days=1)
    return following


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _listing(directory: Path) -> list[str]:
    return sorted(path.name for path in directory.iterdir())


def test_dry_run_reports_reconciliation_without_touching_files(tmp_path):
    parquet_dir = tmp_path / "market"
    _write_market(parquet_dir)
    before_hashes = {name: _sha(parquet_dir / name) for name in _listing(parquet_dir)}
    backup_root = tmp_path / "backup"

    report = realign_back_factors(parquet_dir, backup_dir=backup_root)

    assert report.apply is False and report.applied is False
    assert report.backup_dir is None
    assert report.years == [2020, 2021]
    assert report.total_rows == 18
    assert report.deviation_before == 2
    assert report.deviation_after == 0
    assert report.anomalous_rows == 1

    y2020, y2021 = report.year_reports
    assert (y2020.year, y2020.rows) == (2020, 11)
    assert (y2020.start_date, y2020.end_date) == ("2020-01-02", "2020-01-10")
    assert (y2021.year, y2021.rows) == (2021, 7)
    assert (y2021.start_date, y2021.end_date) == ("2021-01-04", "2021-01-06")
    assert y2020.deviation_before == 2 and y2020.deviation_after == 0
    assert y2021.deviation_before == 0 and y2021.deviation_after == 0
    assert y2020.anomalous_rows == 0 and y2021.anomalous_rows == 1
    assert y2020.factor_ratio_max == pytest.approx(5.97, abs=1e-6)
    assert y2020.factor_ratio_min == pytest.approx(2.0 / 2.2, abs=1e-6)
    assert y2021.factor_ratio_max == pytest.approx(5.97, abs=1e-6)

    assert len(report.top_anomalies) == 2
    first, second = report.top_anomalies
    assert (first.date, first.code) == ("2020-01-06", "sz.302132")
    assert first.old_factor == 5.97
    assert first.new_factor == pytest.approx(1.0, abs=1e-9)
    assert first.deviation_pp_before > 400
    assert first.deviation_pp_after == pytest.approx(0.0, abs=0.01)
    assert (second.date, second.code) == ("2020-01-09", "sh.600000")
    assert second.old_factor == 2.0
    assert second.new_factor == pytest.approx(2.2, abs=1e-9)
    assert second.old_return_pct == pytest.approx(0.0, abs=0.01)
    assert second.new_return_pct == pytest.approx(10.0, abs=0.01)
    assert second.pct_chg == pytest.approx(10.0, abs=0.01)
    assert second.deviation_pp_before == pytest.approx(10.0, abs=0.02)
    assert second.deviation_pp_after == pytest.approx(0.0, abs=0.01)

    # dry-run 不改文件字节、不产生替换文件、不建备份目录
    assert {name: _sha(parquet_dir / name) for name in _listing(parquet_dir)} == before_hashes
    assert _listing(parquet_dir) == ["2020.parquet", "2021.parquet"]
    assert not backup_root.exists()


def test_dry_run_with_year_range_only_processes_requested_years(tmp_path):
    parquet_dir = tmp_path / "market"
    _write_market(parquet_dir)

    report = realign_back_factors(parquet_dir, years=[2021])

    assert report.years == [2021]
    assert [item.year for item in report.year_reports] == [2021]
    assert report.total_rows == 7
    assert report.deviation_before == 0
    assert report.anomalous_rows == 1


def test_missing_target_year_file_raises(tmp_path):
    parquet_dir = tmp_path / "market"
    _write_market(parquet_dir)
    with pytest.raises(RealignError, match="2019"):
        realign_back_factors(parquet_dir, years=[2019])


def test_apply_backs_up_verifies_and_writes_consistent_factors(tmp_path):
    parquet_dir = tmp_path / "market"
    _write_market(parquet_dir)
    original_frames = {name: pd.read_parquet(parquet_dir / name) for name in _listing(parquet_dir)}
    original_hashes = {name: _sha(parquet_dir / name) for name in original_frames}
    backup_root = tmp_path / "backup"

    report = realign_back_factors(parquet_dir, backup_dir=backup_root, apply=True)

    assert report.applied is True and report.apply is True
    assert report.deviation_before == 2 and report.deviation_after == 0
    assert report.post_check_rows > 0

    backup_dir = Path(report.backup_dir)
    assert backup_dir.parent == backup_root
    assert backup_dir.name.startswith("back_factor_realign_")
    assert _listing(backup_dir) == ["2020.parquet", "2021.parquet"]
    for name in _listing(backup_dir):
        assert _sha(backup_dir / name) == original_hashes[name]
        pd.testing.assert_frame_equal(pd.read_parquet(backup_dir / name), original_frames[name])

    # 无临时文件残留；行数、列与全部非因子列完全不变
    assert _listing(parquet_dir) == ["2020.parquet", "2021.parquet"]
    written = {name: pd.read_parquet(parquet_dir / name) for name in _listing(parquet_dir)}
    for name, after in written.items():
        before = original_frames[name]
        assert len(after) == len(before)
        assert list(after.columns) == list(before.columns)
        pd.testing.assert_frame_equal(
            before.drop(columns=["back_factor"]).reset_index(drop=True),
            after.drop(columns=["back_factor"]).reset_index(drop=True),
        )

    combined = pd.concat([written["2020.parquet"], written["2021.parquet"]], ignore_index=True)
    for _code, group in combined.sort_values(["code", "date"]).groupby("code"):
        group = group.reset_index(drop=True)
        close = group["close"].to_numpy(dtype=float)
        factor = group["back_factor"].to_numpy(dtype=float)
        preclose = group["preclose"].to_numpy(dtype=float)
        adj = compute_adj_close(
            group[["date", "close", "preclose", "tradestatus", "back_factor"]]
        )["adjClose"].to_numpy(dtype=float)
        valid = np.isfinite(close) & (close > 0)
        np.testing.assert_allclose(close[valid] * factor[valid], adj[valid], rtol=0, atol=1e-9)

        product = close * factor
        for index in range(1, len(group)):
            previous, current = product[index - 1], product[index]
            if np.isfinite(previous) and previous > 0 and np.isfinite(current) and current > 0:
                assert current / previous - 1 == pytest.approx(
                    close[index] / preclose[index] - 1, abs=1e-9
                )

    # 302132：跨年因子拼接假收益消失，因子沿 1.0 基准平滑
    sz = combined[combined["code"] == "sz.302132"].sort_values("date")
    sz_product = (sz["close"] * sz["back_factor"]).to_numpy(dtype=float)
    assert np.max(np.abs(sz_product[1:] / sz_product[:-1] - 1)) < 0.05
    np.testing.assert_allclose(sz["back_factor"].to_numpy(dtype=float), 1.0, rtol=0, atol=1e-9)

    # 停牌行因子不变；空收盘价异常行沿用前一行因子
    sh = combined[combined["code"] == "sh.600000"].sort_values("date").set_index("date")
    assert sh.loc["2020-01-08", "back_factor"] == sh.loc["2020-01-07", "back_factor"]
    assert sh.loc["2020-01-08", "back_factor"] == pytest.approx(2.0, abs=1e-9)
    assert sh.loc["2021-01-05", "back_factor"] == sh.loc["2021-01-04", "back_factor"]
    assert sh.loc["2021-01-05", "back_factor"] == pytest.approx(2.2, abs=1e-9)

    # 只在 2021 出现的 001872 按自身首行原始因子 5.97 锚定
    sz2 = combined[combined["code"] == "sz.001872"]
    np.testing.assert_allclose(sz2["back_factor"].to_numpy(dtype=float), 5.97, rtol=0, atol=1e-9)


def test_second_apply_is_idempotent(tmp_path):
    parquet_dir = tmp_path / "market"
    _write_market(parquet_dir)
    backup_root = tmp_path / "backup"

    first = realign_back_factors(parquet_dir, backup_dir=backup_root, apply=True)
    first_frames = {name: pd.read_parquet(parquet_dir / name) for name in _listing(parquet_dir)}
    first_hashes = {name: _sha(parquet_dir / name) for name in first_frames}

    second = realign_back_factors(parquet_dir, backup_dir=backup_root, apply=True)

    assert second.applied is True
    assert second.backup_dir != first.backup_dir
    assert Path(second.backup_dir).is_dir()
    assert _listing(Path(second.backup_dir)) == ["2020.parquet", "2021.parquet"]
    for name in _listing(Path(second.backup_dir)):
        assert _sha(Path(second.backup_dir) / name) == first_hashes[name]

    assert second.deviation_before == 0
    assert second.deviation_after == 0
    assert second.top_anomalies == []
    assert second.anomalous_rows == first.anomalous_rows == 1
    for item in second.year_reports:
        assert item.factor_ratio_min == pytest.approx(1.0, abs=1e-9)
        assert item.factor_ratio_max == pytest.approx(1.0, abs=1e-9)

    for name in _listing(parquet_dir):
        after = pd.read_parquet(parquet_dir / name)
        before = first_frames[name]
        pd.testing.assert_frame_equal(
            after.drop(columns=["back_factor"]), before.drop(columns=["back_factor"])
        )
        np.testing.assert_allclose(
            after["back_factor"].to_numpy(dtype=float),
            before["back_factor"].to_numpy(dtype=float),
            rtol=0,
            atol=1e-12,
        )


def test_apply_handles_large_accumulated_factor_magnitudes_with_relative_invariant(tmp_path):
    """早年异常比值（如 1991 年 100 倍跳变）累计出 1e16 级因子时，写后校验按相对误差通过。

    绝对容差 1e-9 在 1e17 量级的复权价上小于一个 float64 ulp（约 16），会把正确结果误判为失败。
    """
    parquet_dir = tmp_path / "market"
    rows = [_bar("sh.600602", "2020-01-02", 10.0, 10.0, back_factor=1.0)]
    price = 10.0
    day = date(2020, 1, 2)
    for _ in range(20):
        day = _next_weekday(day)
        previous, price = price, round(price * 37.3, 2)
        rows.append(_bar("sh.600602", day.isoformat(), price, previous, back_factor=1.0))
    # 换个基准重挂（preclose 与上一行 close 脱钩）：adjClose 停在约 2.7e32，
    # 因子 = adjClose / close 跳到约 2.6e31，一个 float64 ulp 远大于 1e-9
    day = _next_weekday(day)
    rows.append(_bar("sh.600602", day.isoformat(), 10.37, 10.37, back_factor=1.0))
    # 次日为非除权日（preclose == 上一行 close）
    day = _next_weekday(day)
    rows.append(_bar("sh.600602", day.isoformat(), 10.5, 10.37, back_factor=1.0))
    ParquetStore(parquet_dir).merge(pd.DataFrame(rows, columns=STORE_COLUMNS))
    backup_root = tmp_path / "backup"

    report = realign_back_factors(parquet_dir, backup_dir=backup_root, apply=True)

    assert report.applied is True
    assert report.post_check_rows == len(rows)
    written = pd.read_parquet(parquet_dir / "2020.parquet").sort_values("date")
    factor = written["back_factor"].to_numpy(dtype=float)
    close = written["close"].to_numpy(dtype=float)
    assert factor[-2] > 1e30
    # 非除权日（preclose == 上一行 close）因子逐位沿用上一行，不漂移
    assert factor[-1] == factor[-2]
    # 恒等式按相对误差成立：|close × factor − adjClose| ≤ 1e-9 × adjClose
    adj = np.empty(len(rows))
    adj[0] = 10.0
    preclose = written["preclose"].to_numpy(dtype=float)
    for index in range(1, len(rows)):
        adj[index] = adj[index - 1] * (close[index] / preclose[index])
    assert np.max(np.abs(close * factor - adj)) > 1e-9  # 旧绝对容差下会误判失败
    np.testing.assert_allclose(close * factor, adj, rtol=1e-9, atol=0)

    # 报告里超大因子用紧凑格式打印，不把几十位小数铺满表格
    text = format_realign_report(report)
    anomaly_lines = [line for line in text.splitlines() if "sh.600602" in line]
    assert anomaly_lines and max(len(line) for line in anomaly_lines) < 200


def test_apply_aborts_without_writes_when_backup_hash_mismatches(tmp_path, monkeypatch):
    parquet_dir = tmp_path / "market"
    _write_market(parquet_dir)
    before = {name: _sha(parquet_dir / name) for name in _listing(parquet_dir)}
    backup_root = tmp_path / "backup"

    def corrupt_copy(src, dst, *args, **kwargs):
        Path(dst).write_bytes(b"corrupted backup")
        return dst

    monkeypatch.setattr(realign_module.shutil, "copy2", corrupt_copy)

    with pytest.raises(RealignError, match="SHA-256") as excinfo:
        realign_back_factors(parquet_dir, backup_dir=backup_root, apply=True)

    assert "备份目录" in str(excinfo.value)
    assert _listing(parquet_dir) == ["2020.parquet", "2021.parquet"]
    assert {name: _sha(parquet_dir / name) for name in _listing(parquet_dir)} == before


def test_after_apply_callback_runs_only_on_apply_and_error_is_recorded(tmp_path):
    parquet_dir = tmp_path / "market"
    _write_market(parquet_dir)
    backup_root = tmp_path / "backup"
    calls: list[str] = []

    dry = realign_back_factors(
        parquet_dir,
        backup_dir=backup_root,
        apply=False,
        after_apply=lambda: calls.append("dry"),
    )
    assert dry.applied is False and calls == []
    assert not backup_root.exists()

    report = realign_back_factors(
        parquet_dir,
        backup_dir=backup_root,
        apply=True,
        after_apply=lambda: calls.append("apply"),
    )
    assert report.applied is True and calls == ["apply"]
    assert report.alias_refresh_error is None

    def boom() -> None:
        raise RuntimeError("alias 刷新失败")

    failed = realign_back_factors(
        parquet_dir, backup_dir=backup_root, apply=True, after_apply=boom
    )
    assert failed.applied is True
    assert "alias 刷新失败" in failed.alias_refresh_error


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        (None, None),
        ("2021", [2021]),
        ("2020-2022", [2020, 2021, 2022]),
        ("2020,2022", [2020, 2022]),
        ("2020, 2021-2022", [2020, 2021, 2022]),
    ],
)
def test_parse_years_spec(spec, expected):
    assert parse_years(spec) == expected


@pytest.mark.parametrize("spec", ["", "abc", "2022-2020", "2020-", "-2020", "2020,"])
def test_parse_years_rejects_invalid(spec):
    with pytest.raises(ValueError):
        parse_years(spec)


def test_cli_default_is_dry_run_and_prints_report(tmp_path, capsys):
    parquet_dir = tmp_path / "market"
    _write_market(parquet_dir)
    before = {name: _sha(parquet_dir / name) for name in _listing(parquet_dir)}
    backup_root = tmp_path / "backup"

    code = cli.main(["--parquet-dir", str(parquet_dir), "--backup-dir", str(backup_root)])

    assert code == 0
    output = capsys.readouterr().out
    assert "dry-run" in output
    assert "2020" in output and "2021" in output
    assert "sz.302132" in output
    assert "18" in output
    assert {name: _sha(parquet_dir / name) for name in _listing(parquet_dir)} == before
    assert not backup_root.exists()


def test_cli_apply_year_range_only_rewrites_selected_year(tmp_path, capsys):
    parquet_dir = tmp_path / "market"
    _write_market(parquet_dir)
    backup_root = tmp_path / "backup"
    hash_2020 = _sha(parquet_dir / "2020.parquet")
    hash_2021 = _sha(parquet_dir / "2021.parquet")

    code = cli.main(
        [
            "--parquet-dir",
            str(parquet_dir),
            "--years",
            "2020",
            "--backup-dir",
            str(backup_root),
            "--apply",
        ]
    )

    assert code == 0
    output = capsys.readouterr().out
    assert "apply" in output and "2020" in output
    assert _sha(parquet_dir / "2020.parquet") != hash_2020
    assert _sha(parquet_dir / "2021.parquet") == hash_2021
    backup_dirs = list(backup_root.iterdir())
    assert len(backup_dirs) == 1
    assert _listing(backup_dirs[0]) == ["2020.parquet"]
    written = pd.read_parquet(parquet_dir / "2020.parquet")
    assert len(written) == 11
    sz = written[written["code"] == "sz.302132"].sort_values("date")
    products = (sz["close"] * sz["back_factor"]).to_numpy(dtype=float)
    np.testing.assert_allclose(
        products[1:] / products[:-1] - 1,
        sz["close"].to_numpy(dtype=float)[1:] / sz["preclose"].to_numpy(dtype=float)[1:] - 1,
        rtol=0,
        atol=1e-9,
    )
    np.testing.assert_allclose(
        sz["back_factor"].to_numpy(dtype=float), 1.0, rtol=0, atol=1e-9
    )


def test_cli_apply_with_meta_dir_refreshes_code_aliases(tmp_path, capsys):
    """带 `--meta-dir` 的 --apply 写盘成功后自动刷新 code_alias（manual 4 对落库）。"""
    parquet_dir = tmp_path / "market"
    _write_market(parquet_dir)
    backup_root = tmp_path / "backup"
    meta_dir = tmp_path / "meta"

    code = cli.main(
        [
            "--parquet-dir",
            str(parquet_dir),
            "--backup-dir",
            str(backup_root),
            "--meta-dir",
            str(meta_dir),
            "--apply",
        ]
    )

    assert code == 0
    output = capsys.readouterr().out
    assert "代码映射已刷新" in output
    conn = sqlite3.connect(meta_dir / "meta.db")
    try:
        manual = dict(
            conn.execute(
                "SELECT alias_code, master_code FROM code_alias WHERE source = 'manual'"
            ).fetchall()
        )
    finally:
        conn.close()
    assert manual == {
        "sz.300114": "sz.302132",
        "sz.000043": "sz.001914",
        "sz.000022": "sz.001872",
        "sh.600849": "sh.601607",
    }


def test_cli_apply_without_meta_dir_does_not_touch_meta_db(tmp_path):
    parquet_dir = tmp_path / "market"
    _write_market(parquet_dir)
    backup_root = tmp_path / "backup"

    code = cli.main(
        ["--parquet-dir", str(parquet_dir), "--backup-dir", str(backup_root), "--apply"]
    )

    assert code == 0
    assert not (tmp_path / "meta").exists()


def test_cli_runs_as_module_and_defaults_to_dry_run(tmp_path):
    parquet_dir = tmp_path / "market"
    _write_market(parquet_dir)
    before = {name: _sha(parquet_dir / name) for name in _listing(parquet_dir)}
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}

    completed = subprocess.run(
        [sys.executable, "-m", "app.realign_back_factor", "--parquet-dir", str(parquet_dir)],
        cwd=BACKEND_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=60,
    )

    assert completed.returncode == 0, completed.stderr
    assert "dry-run" in completed.stdout
    assert "2021" in completed.stdout
    assert {name: _sha(parquet_dir / name) for name in _listing(parquet_dir)} == before
    assert not (tmp_path / "market_backup").exists()


def test_cli_reports_failure_with_nonzero_exit(tmp_path, capsys):
    code = cli.main(["--parquet-dir", str(tmp_path / "missing")])
    assert code == 1
    assert "失败" in capsys.readouterr().out
