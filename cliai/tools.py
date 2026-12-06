"""Local tools the model can call: Python execution and shell commands."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile

MAX_OUTPUT = 8000


def python_schema() -> dict:
    return {
        "type": "function",
        "function": {
            "name": "execute_python",
            "description": "Run Python code locally and return stdout/stderr. Use for computations, data processing, scripting, or checking results.",
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {"type": "string", "description": "The Python code to run."},
                    "timeout": {"type": "integer", "description": "Max seconds to run (default 30)."},
                },
                "required": ["code"],
            },
        },
    }


def bash_schema() -> dict:
    return {
        "type": "function",
        "function": {
            "name": "execute_bash",
            "description": "Run a shell command locally and return its output. Use for file/system operations.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "The shell command to run."},
                    "timeout": {"type": "integer", "description": "Max seconds to run (default 30)."},
                },
                "required": ["command"],
            },
        },
    }


def run_python(code: str, timeout: int = 30) -> str:
    path = None
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as f:
            f.write(code)
            path = f.name
        p = subprocess.run(
            [sys.executable, path],
            capture_output=True, text=True, timeout=timeout, cwd=os.getcwd(),
        )
        out = p.stdout or ""
        if p.stderr:
            out += ("\n[stderr]\n" if out else "") + p.stderr
        return (f"exit code: {p.returncode}\n{out}" if out else f"exit code: {p.returncode}\n(no output)")[:MAX_OUTPUT]
    except subprocess.TimeoutExpired:
        return f"error: timed out after {timeout}s"
    except Exception as e:  # noqa: BLE001
        return f"error: {e}"
    finally:
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass


def run_bash(command: str, timeout: int = 30) -> str:
    try:
        p = subprocess.run(
            command, shell=True, capture_output=True, text=True,
            timeout=timeout, cwd=os.getcwd(),
        )
        out = p.stdout or ""
        if p.stderr:
            out += ("\n[stderr]\n" if out else "") + p.stderr
        return (f"exit code: {p.returncode}\n{out}" if out else f"exit code: {p.returncode}\n(no output)")[:MAX_OUTPUT]
    except subprocess.TimeoutExpired:
        return f"error: timed out after {timeout}s"
    except Exception as e:  # noqa: BLE001
        return f"error: {e}"
