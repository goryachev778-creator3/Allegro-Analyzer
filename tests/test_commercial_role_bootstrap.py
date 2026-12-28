"""The obsolete SQL password workflow must stay disabled."""
from pathlib import Path
import subprocess
import sys
import commercial_role_bootstrap as setup


def test_retired_bootstrap_has_no_network_or_secret_operations(capsys):
    assert setup.main() == 1
    assert "BLOCKED" in capsys.readouterr().out
    source = Path(setup.__file__).read_text()
    assert "import psycopg" not in source
    assert "getpass(" not in source
    assert "ALTER ROLE" not in source


def test_old_apply_command_fails_without_input():
    result = subprocess.run([sys.executable, setup.__file__, "--apply"],
                            capture_output=True, text=True, timeout=5)
    assert result.returncode == 1
    assert "BLOCKED" in result.stdout
