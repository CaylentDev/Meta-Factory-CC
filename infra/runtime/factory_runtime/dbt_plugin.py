"""Gives dbt's own connection the functions that factory_runtime.lake gives every other one."""
from dbt.adapters.duckdb.plugins import BasePlugin

from factory_runtime import lake


class Plugin(BasePlugin):
    def configure_connection(self, conn):
        lake.register(conn)
