"""Integration test: 0036 moves saved configs off retired models, and rules
scoped to one driver leave other drivers' configs alone."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys

import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (bool(os.environ.get("DOCKER_HOST")) or os.path.exists("/var/run/docker.sock")),
        reason="needs docker for testcontainers postgres",
    ),
]


@pytest.mark.asyncio
async def test_retired_models_move_to_successors(migrated_db: str) -> None:
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    this_dir = os.path.dirname(os.path.abspath(__file__))
    cp_dir = os.path.dirname(os.path.dirname(this_dir))
    alembic_bin = os.path.join(os.path.dirname(sys.executable), "alembic")
    if not os.path.exists(alembic_bin):
        alembic_bin = shutil.which("alembic") or alembic_bin
    ini = os.path.join(cp_dir, "alembic.ini")
    env = {**os.environ, "DATABASE_URL": migrated_db, "PYTHONPATH": cp_dir}

    def _alembic(*args: str) -> None:
        subprocess.run([alembic_bin, "-c", ini, *args], check=True, env=env, cwd=cp_dir)

    async def _one(conn, sql: str):
        return (await conn.execute(text(sql))).scalar_one()

    def _container(cid: str, driver: str, model: str, tenant: str = "ten_m30") -> str:
        return (
            f"('{cid}', '{tenant}', '{cid}', 'd_{cid}', 'v_{cid}', 't', 'test', "
            f"'{{\"driver\":\"{driver}\",\"model\":\"{model}\",\"tools\":[\"bash\"]}}'::jsonb, "
            "'running')"
        )

    engine = create_async_engine(migrated_db)
    _alembic("downgrade", "0035_nanobot_initial_files")
    try:
        async with engine.begin() as conn:
            await conn.execute(text(
                "INSERT INTO tenants (id, name, limits, status) "
                "VALUES ('ten_m30', 'M30', '{}'::jsonb, 'active'), "
                "('ten_m30_custom', 'M30 custom', '{}'::jsonb, 'active')"))
            await conn.execute(text(
                "INSERT INTO credentials (id, tenant_id, provider, auth_method, base_url, "
                "key_ciphertext, key_last4) VALUES "
                "('cred_m30_custom', 'ten_m30_custom', 'openai', 'api_key', "
                "'https://gateway.invalid/v1', CAST('test' AS bytea), 'test')"))
            await conn.execute(text(
                "INSERT INTO templates (id, tenant_id, name, driver, model) VALUES "
                "('tpl_m30_free', 'ten_m30', 'a', 'opencode', 'opencode/mimo-v2.5-free'), "
                "('tpl_m30_codex', 'ten_m30', 'b', 'codex', 'gpt-5.6-sol'), "
                "('tpl_m30_api', 'ten_m30', 'c', 'api', 'gpt-5.6-sol'), "
                "('tpl_m30_kept', 'ten_m30', 'd', 'codex', 'gpt-6-luna'), "
                "('tpl_m30_none', 'ten_m30', 'e', 'vanilla', NULL), "
                "('tpl_m30_alias_api', 'ten_m30', 'f', 'api', 'opus'), "
                "('tpl_m30_alias_cc', 'ten_m30', 'g', 'claude-code', 'opus'), "
                "('tpl_m30_nb', 'ten_m30', 'h', 'nanobot', 'claude-sonnet-4-5'), "
                "('tpl_m30_custom', 'ten_m30_custom', 'i', 'codex', 'gpt-5.5')"))
            await conn.execute(text(
                "INSERT INTO containers "
                "(id, tenant_id, name, docker_name, volume_name, shim_token, image_tag, "
                " config, status) VALUES "
                + ", ".join([
                    _container("cnt_m30_sonnet", "vanilla", "claude-sonnet-4-5"),
                    _container("cnt_m30_codex", "codex", "gpt-5.5"),
                    _container("cnt_m30_opencode", "opencode", "gpt-5.5"),
                    _container("cnt_m30_go", "opencode", "opencode-go/qwen3.7-max"),
                    _container("cnt_m30_old_free", "opencode", "opencode/hy3-free"),
                    _container("cnt_m30_codex_54", "codex", "gpt-5.4"),
                    _container("cnt_m30_opencode_54", "opencode", "gpt-5.4"),
                    _container("cnt_m30_nb", "nanobot", "claude-sonnet-4-5"),
                    _container("cnt_m30_custom", "codex", "gpt-5.5", "ten_m30_custom"),
                ])))

        _alembic("upgrade", "head")

        async with engine.begin() as conn:
            templates = dict((await conn.execute(text(
                "SELECT id, model FROM templates "
                "WHERE tenant_id IN ('ten_m30', 'ten_m30_custom')"))).all())
            assert templates == {
                "tpl_m30_free": "opencode/mimo-v2.6-flash-free",
                "tpl_m30_codex": "gpt-6.1-sol",
                "tpl_m30_api": "gpt-5.6-sol",
                "tpl_m30_kept": "gpt-6-luna",
                "tpl_m30_none": None,
                "tpl_m30_alias_api": "claude-opus-5-5",
                "tpl_m30_alias_cc": "opus",
                "tpl_m30_nb": "claude-sonnet-4-5",
                "tpl_m30_custom": "gpt-5.5",
            }
            models = dict((await conn.execute(text(
                "SELECT id, config->>'model' FROM containers "
                "WHERE tenant_id IN ('ten_m30', 'ten_m30_custom')"))).all())
            assert models == {
                "cnt_m30_sonnet": "claude-sonnet-5-5",
                "cnt_m30_codex": "gpt-6.1-sol",
                "cnt_m30_opencode": "gpt-5.5",
                "cnt_m30_go": "opencode-go/qwen4-max",
                "cnt_m30_old_free": "opencode/hy4-flash-free",
                "cnt_m30_codex_54": "gpt-6.1-sol",
                "cnt_m30_opencode_54": "gpt-5.4",
                "cnt_m30_nb": "claude-sonnet-4-5",
                "cnt_m30_custom": "gpt-5.5",
            }
            # Only the model changes; the rest of the config is untouched.
            assert await _one(
                conn, "SELECT config->'tools' FROM containers WHERE id='cnt_m30_codex'"
            ) == ["bash"]
    finally:
        _alembic("upgrade", "head")
        async with engine.begin() as conn:
            for table in ("containers", "templates", "credentials"):
                await conn.execute(text(
                    f"DELETE FROM {table} WHERE tenant_id IN ('ten_m30', 'ten_m30_custom')"))
            await conn.execute(text(
                "DELETE FROM tenants WHERE id IN ('ten_m30', 'ten_m30_custom')"))
        await engine.dispose()
