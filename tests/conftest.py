import pytest

from agent import db

A = lambda x: pytest.approx(x, abs=0.01)
def q(con, sql): return con.execute(sql).fetchall()


@pytest.fixture(scope="session")
def con():
    return db.connect()
