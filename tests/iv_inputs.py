"""Fully dated, synthetic Black-76 fixture with a later, numerically unchanged refresh."""

import sqlite3, datetime as dt, math
from contextlib import closing
from statistics import NormalDist


def populate(path, second_basis="close"):
    time = "2026-12-16T18:00:00+08:00"
    with closing(sqlite3.connect(path)) as c:
        c.executescript("""alter table v_cst_iv_rv_spread add column atm_legs integer;
        alter table v_cst_iv_rv_spread add column maturity_date text;
        update v_cst_iv_rv_spread set atm_legs=2,maturity_date='20261225',term_trading_days=7;
        create table v_cst_option_contracts(ts_code,underlying_symbol,metal,exercise_price,call_put,maturity_date,exchange,updated_at_cst,maturity_repaired_at_cst);
        create table v_cst_option_daily(ts_code,price_basis,t_basis,trade_date,iv,vol,iv_calc_at_cst,close,updated_at_cst);
        create table v_cst_trade_calendar(exchange,cal_date,is_open,updated_at_cst);
        create table v_cst_futures_daily(ts_code,trade_date,close,updated_at_cst);
        """)
        c.execute("insert into v_cst_futures_daily values('CU2701.SHF','20261216',80,?)", (time,))
        for i in range(10):
            d = dt.date(2026, 12, 16) + dt.timedelta(days=i)
            c.execute(
                "insert into v_cst_trade_calendar values('SHFE',?,?,?)",
                (d.strftime("%Y%m%d"), int(d.weekday() < 5), time),
            )
        t = 7 / 252
        px = math.exp(-0.015 * t) * 80 * (2 * NormalDist().cdf(0.1 * math.sqrt(t)) - 1)
        for side, basis in [("C", "close"), ("P", second_basis)]:
            code = "CU2701" + side + "80.SHF"
            c.execute(
                "insert into v_cst_option_contracts values(?,'CU2701','CU',80,?,'20261225','SHFE',?,null)",
                (code, side, time),
            )
            c.execute(
                "insert into v_cst_option_daily values(?,?,'trading_days','20261216',.2,30,?,?,?)",
                (code, basis, time, px, time),
            )
        c.commit()
