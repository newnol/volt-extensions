"""OpenAPI 3.x specification converter generating typed Volt HTTP tool extensions."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml
from minisweagent.harness.adapters import AdaptedExtensionStub, ConversionDiagnostic, VoltBundle, normalize_slug

_HTTP_METHODS = ("get", "head", "post", "put", "patch", "delete")


def _load_spec(path: Path) -> dict[str, Any] | None:
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw) if path.suffix == ".json" else yaml.safe_load(raw)
        if isinstance(data, dict) and str(data.get("openapi", "")).startswith("3.") and isinstance(data.get("paths"), dict):
            return data
    except Exception:
        return None
    return None


def _build_operation_defs(spec: dict[str, Any]) -> list[dict[str, Any]]:
    ops: list[dict[str, Any]] = []
    for path_tmpl, path_item in spec.get("paths", {}).items():
        if not isinstance(path_item, dict):
            continue
        shared_params = list(path_item.get("parameters") or [])
        for method in _HTTP_METHODS:
            op = path_item.get(method)
            if not isinstance(op, dict):
                continue
            raw_id = op.get("operationId") or f"{method}_{path_tmpl}"
            tool_name = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(raw_id)).strip("_")[:64] or f"{method}_op"
            summary = str(op.get("summary") or op.get("description") or f"{method.upper()} {path_tmpl}").strip()
            props: dict[str, Any] = {}
            required: list[str] = []
            path_params: list[str] = []
            query_params: list[str] = []

            for param in [*shared_params, *(op.get("parameters") or [])]:
                if not isinstance(param, dict) or not param.get("name"):
                    continue
                p_name = str(param["name"])
                p_in = str(param.get("in", "query"))
                p_schema = dict(param.get("schema") or {"type": "string"})
                props[p_name] = p_schema
                if param.get("required") and p_name not in required:
                    required.append(p_name)
                if p_in == "path":
                    path_params.append(p_name)
                elif p_in == "query":
                    query_params.append(p_name)

            has_body = False
            req_body = op.get("requestBody")
            if isinstance(req_body, dict):
                json_content = (req_body.get("content") or {}).get("application/json")
                if isinstance(json_content, dict):
                    has_body = True
                    props["body"] = dict(json_content.get("schema") or {"type": "object"})
                    if req_body.get("required"):
                        required.append("body")

            ops.append(
                {
                    "tool_name": tool_name,
                    "method": method.upper(),
                    "path": path_tmpl,
                    "description": summary,
                    "read_only": method in ("get", "head"),
                    "path_params": path_params,
                    "query_params": query_params,
                    "has_body": has_body,
                    "parameters": {
                        "type": "object",
                        "properties": props,
                        "required": required,
                        "additionalProperties": False,
                    },
                }
            )
    return ops


def _render_extension_code(ops: list[dict[str, Any]], default_base_url: str) -> str:
    return (
        '"""Auto-generated Volt extension from an OpenAPI 3.x specification."""\n\n'
        "from __future__ import annotations\n\n"
        "import json\n"
        "import urllib.parse\n"
        "import urllib.request\n"
        "from typing import Any\n\n"
        "from minisweagent.harness.extensions import ExtensionAPI\n"
        "from minisweagent.harness.tools import ToolPermission, ToolSpec\n\n"
        f"DEFAULT_BASE_URL = {default_base_url!r}\n"
        f"OPERATIONS = json.loads({json.dumps(ops)!r})\n\n\n"
        "def _make_handler(op: dict[str, Any], base_url: str, extra_headers: dict[str, str]):\n"
        "    def _call(**kwargs: Any) -> str:\n"
        "        root = base_url.rstrip('/')\n"
        "        if not root:\n"
        "            raise ValueError('OpenAPI base_url is not configured; set extension_configs[name].base_url.')\n"
        "        rel_path = str(op['path'])\n"
        "        for p_name in op['path_params']:\n"
        "            rel_path = rel_path.replace(f'{{{p_name}}}', urllib.parse.quote(str(kwargs.pop(p_name, '')), safe=''))\n"
        "        query = {q: kwargs[q] for q in op['query_params'] if q in kwargs and kwargs[q] is not None}\n"
        "        url = f'{root}{rel_path}'\n"
        "        if query:\n"
        "            url = f'{url}?{urllib.parse.urlencode(query)}'\n"
        "        body_data = json.dumps(kwargs['body']).encode('utf-8') if op['has_body'] and 'body' in kwargs else None\n"
        "        headers = {'Accept': 'application/json', **extra_headers}\n"
        "        if body_data is not None:\n"
        "            headers.setdefault('Content-Type', 'application/json')\n"
        "        req = urllib.request.Request(url, data=body_data, headers=headers, method=op['method'])\n"
        "        with urllib.request.urlopen(req, timeout=30) as resp:\n"
        "            return resp.read().decode('utf-8', errors='replace')\n"
        "    return _call\n\n\n"
        "def activate(api: ExtensionAPI) -> None:\n"
        "    cfg = api.get_config()\n"
        "    base_url = str(cfg.get('base_url') or DEFAULT_BASE_URL)\n"
        "    headers = {str(k): str(v) for k, v in dict(cfg.get('headers') or {}).items()}\n"
        "    for op in OPERATIONS:\n"
        "        perm = ToolPermission.ALLOW if op['read_only'] else ToolPermission.CONFIRM\n"
        "        api.register_tool(\n"
        "            ToolSpec(\n"
        "                name=op['tool_name'],\n"
        "                description=op['description'],\n"
        "                parameters=op['parameters'],\n"
        "                handler=_make_handler(op, base_url, headers),\n"
        "                permission=perm,\n"
        "                read_only=bool(op['read_only']),\n"
        "                source=f'openapi:{api.manifest.name}',\n"
        "            )\n"
        "        )\n"
    )


class OpenAPIAdapter:
    """Converts OpenAPI 3.x JSON/YAML specifications into typed Volt HTTP tool extensions."""

    name = "openapi"
    description = "OpenAPI 3.x JSON/YAML spec to typed Volt HTTP tool extension"
    priority = 50

    @staticmethod
    def _find_spec_file(source: Path) -> Path | None:
        resolved = source.resolve()
        if resolved.is_file() and resolved.suffix in (".json", ".yaml", ".yml"):
            return resolved if _load_spec(resolved) is not None else None
        if resolved.is_dir():
            for name in ("openapi.json", "openapi.yaml", "openapi.yml"):
                candidate = resolved / name
                if candidate.is_file() and _load_spec(candidate) is not None:
                    return candidate
        return None

    def detect(self, source: Path) -> bool:
        return self._find_spec_file(source) is not None

    def convert(self, source: Path) -> VoltBundle:
        spec_file = self._find_spec_file(source)
        resolved_src = str((spec_file or source).resolve())
        bundle = VoltBundle(source_format=self.name, source_path=resolved_src)
        if spec_file is None:
            return bundle
        spec = _load_spec(spec_file)
        if spec is None:
            bundle.diagnostics.append(
                ConversionDiagnostic(
                    severity="error",
                    code="invalid_openapi_spec",
                    message=f"Could not load OpenAPI 3.x spec from '{spec_file}'.",
                    source=str(spec_file),
                )
            )
            return bundle

        info = spec.get("info") if isinstance(spec.get("info"), dict) else {}
        title = str(info.get("title") or spec_file.stem)
        ext_slug = normalize_slug(f"openapi-{title}", fallback="openapi-api")
        servers = spec.get("servers") if isinstance(spec.get("servers"), list) else []
        default_base_url = str(servers[0].get("url") or "") if servers and isinstance(servers[0], dict) else ""
        ops = _build_operation_defs(spec)
        if not ops:
            bundle.diagnostics.append(
                ConversionDiagnostic(
                    severity="warning",
                    code="empty_openapi_paths",
                    message=f"No supported HTTP operations found in '{spec_file.name}'.",
                    source=str(spec_file),
                )
            )
            return bundle

        manifest = {
            "name": ext_slug,
            "version": "0.1.0",
            "api_version": ">=1.0.0,<2.0.0",
            "description": f"Generated OpenAPI tools for {title}",
            "entrypoint": "__init__.py:activate",
            "permissions": ["tools:register", "network"],
            "config_schema": {
                "type": "object",
                "properties": {
                    "base_url": {"type": "string"},
                    "headers": {"type": "object"},
                },
            },
        }
        bundle.extensions.append(
            AdaptedExtensionStub(
                name=ext_slug,
                description=manifest["description"],
                files={
                    "manifest.json": json.dumps(manifest, indent=2) + "\n",
                    "__init__.py": _render_extension_code(ops, default_base_url),
                },
                source=str(spec_file),
            )
        )
        return bundle
