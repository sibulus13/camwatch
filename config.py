"""The one place site settings come from: cameras, towel zones, ports, the robot's schedule, and where secrets live.

Reads `config.json` beside this file (copy `config.example.json`), or the file named by the
CAMWATCH_CONFIG environment variable. `config.json` is git-ignored: it describes one home.
The camera password and the Home Assistant token are never in the config: each comes from an environment
variable, or from the `.env` file the config points to.

The file must match `contracts/config.v1.json`; rules are checked by `rules.py`. No message quotes a
value from the config, because a stream address can hold a password.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

from jsonschema import Draft202012Validator, ValidationError

HERE = Path(__file__).resolve().parent
SCHEMA_FILE = HERE / "contracts" / "config.v1.json"
CONFIG_VAR = "CAMWATCH_CONFIG"
DEFAULT_PASSWORD_VAR = "CAMERA_PASSWORD"
DEFAULT_TOKEN_VAR = "HOME_ASSISTANT_TOKEN"
# Xiongmai / ICSee stream address; another brand sets "rtsp_url" on its camera entry
DEFAULT_RTSP_URL = "rtsp://{host}:554/user={user}&password={password}&channel=1&stream=0.sdp?real_stream"
PLACEHOLDER = re.compile(r"\{(host|user|password)\}")
CONTROL_CHARACTER = re.compile(r"[\x00-\x1f\x7f-\x9f]")


class ConfigError(RuntimeError):
    """The config or the password is missing or incomplete."""


def printable(text: str) -> str:
    """A name from the config, safe to print on one line: control characters are escaped."""
    return "".join(c if c.isprintable() else c.encode("unicode_escape").decode("ascii") for c in text)


def bad_number(config: object) -> tuple | None:
    """The path of a number that is not finite or too large to hold, anywhere in the file."""
    todo: list[tuple[tuple, object]] = [((), config)]
    while todo:
        path, value = todo.pop()
        if isinstance(value, (int, float)) and not abs(value) <= sys.float_info.max:  # `not <=` also catches NaN
            return path
        children = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
        todo.extend(((*path, key), child) for key, child in children)
    return None


def schema_problem(error: ValidationError) -> tuple[tuple, str]:
    """Where the config breaks the schema and which keyword failed, without the value (error.message quotes it)."""
    path, keyword = tuple(error.absolute_path), str(error.validator)
    if "propertyNames" in error.absolute_schema_path:  # here the bad key itself is the instance
        path = (*path, error.instance)
    if keyword == "required":
        keyword += " " + next(key for key in error.validator_value if key not in error.instance)
    return path, keyword


def find_problem(config: object) -> tuple[tuple, str] | None:
    """The first thing wrong with the parsed file: the path of the bad key, and why it is refused."""
    path = bad_number(config)
    if path is not None:
        return path, "a number that is not finite"
    schema = json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))
    del schema["properties"]["rules"]  # rules.check_rule refuses bad rules
    error = next(Draft202012Validator(schema).iter_errors(config), None)
    if error:
        return schema_problem(error)
    # `$` in a schema pattern also accepts a line break at the end
    texts = [(("password_var",), config.get("password_var", ""))]
    texts += [(("cameras", name, key), entry.get(key, ""))
              for name, entry in config["cameras"].items() for key in ("host", "rtsp_url")]
    texts += [(("robot_meet", key), value) for key, value in config.get("robot_meet", {}).items() if isinstance(value, str)]
    for path, text in texts:
        if CONTROL_CHARACTER.search(text):
            return path, "a control character"
    if "leak_watch" in config and config["leak_watch"]["camera"] not in config["cameras"]:
        return ("leak_watch", "camera"), "not a key of cameras"
    return None


def load() -> dict:
    path = Path(os.environ.get(CONFIG_VAR) or HERE / "config.json")
    shown = printable(str(path))
    try:
        config = json.loads(path.read_text(encoding="utf-8-sig"))  # -sig: tolerate a byte-order mark
    except FileNotFoundError:
        raise ConfigError(f"no config at {shown}: copy config.example.json to config.json and edit it") from None
    except OSError as e:
        raise ConfigError(f"{shown} cannot be read ({type(e).__name__})") from None
    except UnicodeDecodeError:
        raise ConfigError(f"{shown} is not UTF-8 text: save it as UTF-8") from None
    except (ValueError, RecursionError) as e:
        raise ConfigError(f"{shown} is not valid JSON (line {getattr(e, 'lineno', 'unknown')})") from None
    problem = find_problem(config)
    if problem:
        where = printable(".".join(map(str, problem[0]))) or "top level"
        raise ConfigError(f"{shown} is not valid at {where}: {problem[1]}")
    if "viewer_port" in config:
        config["viewer_port"] = int(config["viewer_port"])  # JSON Schema counts 8765.0 as an integer
    config["_dir"] = str(path.resolve().parent)
    return config


def stream_address(template: str, host: str, user: str, secret: str) -> str:
    """The RTSP address with its placeholders filled in; any other brace is refused."""
    if re.search(r"[{}]", PLACEHOLDER.sub("", template)):
        raise ConfigError("rtsp_url may hold only {host}, {user} and {password} in braces")
    values = {"host": host, "user": user, "password": secret}
    return PLACEHOLDER.sub(lambda match: values[match[1]], template)  # one pass: a value is never filled in again


def read_env_value(text: str, name: str) -> str | None:
    """The value of `name` in the text of a .env file, without quotes."""
    for line in text.splitlines():
        key, _, value = line.strip().partition("=")
        if key.strip() == name:
            return value.strip().strip("\"'")
    return None


def secret(config: dict, name: str) -> str | None:
    """The value of one variable: the environment first, then the .env file the config names."""
    value = os.environ.get(name)
    env_file = Path(config["_dir"]) / config.get("env_file", ".env")
    if not value and env_file.exists():
        try:
            value = read_env_value(env_file.read_text(encoding="utf-8-sig"), name)  # -sig: tolerate a byte-order mark
        except (OSError, UnicodeDecodeError):
            raise ConfigError("the file named by `env_file` cannot be read as UTF-8 text") from None
    return value


def password(config: dict) -> str:
    """The camera password."""
    value = secret(config, config.get("password_var", DEFAULT_PASSWORD_VAR))
    if not value:
        raise ConfigError("camera password not found: set the variable named by `password_var` in the "
                          "environment or in the file named by `env_file`")
    return value


def home_assistant_token(config: dict) -> str:
    """The Home Assistant access token. One that cannot stand in a request header is refused here, without showing it."""
    value = secret(config, config["robot_meet"].get("token_var", DEFAULT_TOKEN_VAR))
    if not value or not re.fullmatch(r"[\x21-\x7e]+", value):
        raise ConfigError("no usable Home Assistant token: set the variable named by `robot_meet.token_var` in the "
                          "environment or in the file named by `env_file`")
    return value


try:
    CONFIG = load()
except ConfigError as e:  # every script imports this module first, so each ends here with one line and exit code 1
    raise SystemExit(f"config problem: {e}") from None
