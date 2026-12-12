"""Turn parsed documentation into an OpenAPI 3 document."""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from typing import Any

from .constants import CONTENT_TYPE, OPENAPI_VERSION, PRODUCT_VERSION_KEY, REPOSITORY_URL, SOURCE_URL
from .parser import PATH_PARAMETER_PATTERN, Documentation, Param, Route, Section

METHOD_ORDER = ("get", "post", "put", "patch", "delete")
BODY_METHODS = frozenset({"post", "put", "patch", "delete"})
ACTION_NAMES = {"index": "list", "show": "get", "destroy": "delete", "bulk_destroy": "bulk_delete"}
SUCCESS_DESCRIPTIONS = {"201": "Created", "204": "No Content"}
NESTED_ONLY_PHRASE = "nested relationships route"
GLOBAL_ERRORS = {
    "403": "Forbidden: missing or invalid API key",
    "429": "Too Many Requests: rate limit is 3000 requests per 5 minutes",
}
# Documented error descriptions equal to these are replaced by a shared `components/responses` entry.
ERROR_PHRASES = {
    "400": "Bad Request",
    "401": "Unauthorized",
    "403": "Forbidden",
    "404": "Not Found",
    "415": "Unsupported Media Type",
    "422": "Unprocessable Entity",
    "423": "Locked",
    "429": "Too Many Requests",
}
PAGE_BOUNDS = {"page[size]": {"minimum": 1, "maximum": 1000}, "page[number]": {"minimum": 1}}
SCHEMA_REF = "#/components/schemas/"
RESPONSE_REF = "#/components/responses/"

COMPONENT_SCHEMAS: dict[str, dict] = {
    "JsonApiResource": {
        "type": "object",
        "properties": {
            "id": {"type": "string"},
            "type": {"type": "string"},
            "attributes": {"type": "object", "additionalProperties": True},
            "relationships": {"type": "object", "additionalProperties": True},
            "links": {"type": "object", "additionalProperties": True},
        },
    },
    "JsonApiDocument": {
        "type": "object",
        "properties": {
            "data": {
                "oneOf": [
                    {"$ref": f"{SCHEMA_REF}JsonApiResource"},
                    {"type": "array", "items": {"$ref": f"{SCHEMA_REF}JsonApiResource"}},
                ]
            },
            "included": {"type": "array", "items": {"$ref": f"{SCHEMA_REF}JsonApiResource"}},
            "meta": {"type": "object", "additionalProperties": True},
            "links": {"type": "object", "additionalProperties": True},
        },
    },
    "JsonApiCollection": {
        "type": "object",
        "properties": {
            "data": {"type": "array", "items": {"$ref": f"{SCHEMA_REF}JsonApiResource"}},
            "included": {"type": "array", "items": {"$ref": f"{SCHEMA_REF}JsonApiResource"}},
            "meta": {"type": "object", "additionalProperties": True},
            "links": {"type": "object", "additionalProperties": True},
        },
    },
    "JsonApiErrors": {
        "type": "object",
        "properties": {
            "errors": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "status": {"type": "string"},
                        "title": {"type": "string"},
                        "detail": {"type": "string"},
                        "source": {"type": "object", "additionalProperties": True},
                    },
                },
            }
        },
    },
}
ERROR_CONTENT = {CONTENT_TYPE: {"schema": {"$ref": f"{SCHEMA_REF}JsonApiErrors"}}}

DESCRIPTION = f"""\
Unofficial, best-effort OpenAPI specification generated from the official IT Glue developer documentation. \
It is not published or endorsed by IT Glue or Kaseya.

- Documentation: {SOURCE_URL}
- Pagination: https://help.itglue.kaseya.com/help/Content/1-admin/it-glue-api/pagination-in-the-it-glue-api.html
- Sorting and filtering: https://help.itglue.kaseya.com/help/Content/1-admin/it-glue-api/sorting-and-filtering-in-the-it-glue-api.html
- Generator and change history: {REPOSITORY_URL}

Requests authenticate with the `x-api-key` header. Payloads use `Content-Type: {CONTENT_TYPE}`.

The version of this document follows the IT Glue product version (see the release notes). When the API \
changes without a product version change, the current date (`YYYYMMDD`) is appended."""


def camel(value: str) -> str:
    first, *rest = [part for part in re.split(r"[_\W]+", value) if part]
    return first.lower() + "".join(part.capitalize() for part in rest)


def pascal(value: str) -> str:
    return "".join(part.capitalize() for part in re.split(r"[_\W]+", value) if part)


def to_openapi_path(path: str) -> str:
    return PATH_PARAMETER_PATTERN.sub(r"{\1}", path)


def path_parameters(path: str) -> list[str]:
    return PATH_PARAMETER_PATTERN.findall(path)


def with_nullable(schema: dict, nullable: bool) -> dict:
    return {**schema, "nullable": True} if nullable else dict(schema)


@dataclass
class BodyNode:
    param: Param | None = None
    children: dict[str, BodyNode] = field(default_factory=dict)
    items: BodyNode | None = None
    required: bool = False

    def child(self, token: str) -> BodyNode:
        if token == "_":
            if self.items is None:
                self.items = BodyNode()
            return self.items
        return self.children.setdefault(token, BodyNode())

    def to_schema(self) -> dict:
        schema: dict = {}
        items, children = self.items, self.children
        if self.param is not None:
            schema = with_nullable(self.param.schema, self.param.nullable)
            if self.param.description:
                schema["description"] = self.param.description
            # Arrays documented without `[_]` describe their elements via the children.
            if items is None and children and self.param.schema.get("type") == "array":
                items, children = BodyNode(children=children), {}
        if items is not None:
            schema["type"] = "array"
            schema["items"] = items.to_schema()
        elif schema.get("type") == "array":
            schema.setdefault("items", {})
        if children:
            schema["type"] = "object"
            schema.pop("items", None)
            schema["properties"] = {name: node.to_schema() for name, node in children.items()}
            required = [name for name, node in children.items() if node.required]
            if required:
                schema["required"] = required
        elif not schema:
            schema["type"] = "object"
        return schema


def build_request_body(params: list[Param], bulk: bool = False) -> dict | None:
    body_params = [param for param in params if param.location == "body"]
    if not body_params:
        return None

    root = BodyNode()
    for param in body_params:
        tokens = re.findall(r"[^\[\]]+", param.name)
        if tokens and tokens[0] != "data":
            tokens.insert(0, "data")
        node = root
        for token in tokens:
            node = node.child(token)
        if node.param is None:
            node.param = param
            node.required = param.required

    data = root.children["data"]
    required = data.required if data.param else any(child.required for child in data.children.values())
    data_schema = data.to_schema()
    if bulk and data_schema.get("type") != "array":
        data_schema = {"oneOf": [data_schema, {"type": "array", "items": copy.deepcopy(data_schema)}]}
    return {
        "required": required,
        "content": {
            CONTENT_TYPE: {
                "schema": {"type": "object", "properties": {"data": data_schema}, "required": ["data"]}
            }
        },
    }


class PathParamIndex:
    """Documented path parameters across all sections, so sibling operations can reuse them."""

    def __init__(self, sections: list[Section]) -> None:
        self.by_path: dict[tuple[str, str], tuple[dict, str]] = {}
        by_name: dict[str, list[dict]] = {}
        for section in sections:
            for route in section.routes:
                in_path = path_parameters(route.path)
                for param in section.params:
                    if param.location == "url" and param.name in in_path:
                        schema = with_nullable(param.schema, param.nullable)
                        self.by_path.setdefault(
                            (to_openapi_path(route.path), param.name), (schema, param.description)
                        )
                        by_name.setdefault(param.name, []).append(schema)
        # A name is only a safe fallback when every documentation of it agrees.
        self.by_name = {
            name: schemas[0] for name, schemas in by_name.items() if all(s == schemas[0] for s in schemas)
        }

    def lookup(self, path: str, name: str) -> tuple[dict, str] | None:
        if (path, name) in self.by_path:
            return self.by_path[(path, name)]
        return (self.by_name[name], "") if name in self.by_name else None


def is_dropped_hash(param: Param, query_names: list[str]) -> bool:
    """`filter` / `page` hashes are redundant once their `filter[id]` style children exist."""
    return param.schema.get("type") == "object" and any(
        other.startswith(f"{param.name}[") for other in query_names
    )


def build_parameters(
    params: list[Param], route: Route, route_paths: list[str], path_index: PathParamIndex | None = None
) -> list[dict]:
    in_path = set(path_parameters(route.path))
    in_other_routes = {name for path in route_paths for name in path_parameters(path)} - in_path
    documented = {param.name: param for param in params}
    query_names = [param.name for param in params if param.location in ("query", "url")]
    dropped_hashes = {
        param.name: param.description
        for param in params
        if param.location == "query" and is_dropped_hash(param, query_names)
    }

    result: dict[tuple[str, str], dict] = {}
    for param in params:
        if param.location == "body":
            continue
        if param.name in in_path:
            location = "path"
        elif param.location == "url" and (
            param.name in in_other_routes or NESTED_ONLY_PHRASE in param.description.lower()
        ):
            continue
        else:
            location = "query"
        if location == "query" and param.name in dropped_hashes:
            continue

        schema, description = with_nullable(param.schema, param.nullable), param.description
        if location == "query":
            parents = [name for name in dropped_hashes if param.name.startswith(f"{name}[")]
            direct_parent = param.name.rsplit("[", 1)[0]
            if direct_parent in dropped_hashes and direct_parent.endswith("[range]"):
                schema = with_nullable({"type": "string"}, param.nullable)
            for parent in parents:
                note = dropped_hashes[parent]
                if note and note not in description:
                    description = f"{description}\n\n{note}" if description else note
            if schema.get("type") == "integer" and param.name in PAGE_BOUNDS:
                schema = {**PAGE_BOUNDS[param.name], **schema}

        key = (location, param.name)
        entry = {
            "name": param.name,
            "in": location,
            "required": location == "path" or param.required,
            "schema": schema,
        }
        if location == "query" and "enum" in schema.get("items", {}):
            entry["style"], entry["explode"] = "form", False
        if description:
            entry["description"] = description
        if key in result:
            result[key]["required"] = result[key]["required"] or entry["required"]
            if "description" in entry:
                result[key].setdefault("description", entry["description"])
            continue
        result[key] = entry

    for name in path_parameters(route.path):
        if ("path", name) not in result:
            entry = {"name": name, "in": "path", "required": True, "schema": {"type": "string"}}
            if name in documented:
                entry["schema"] = dict(documented[name].schema)
            elif found := path_index.lookup(to_openapi_path(route.path), name) if path_index else None:
                entry["schema"] = dict(found[0])
                if found[1]:
                    entry["description"] = found[1]
            result[("path", name)] = entry

    order = {"path": 0, "query": 1}
    return [result[key] for key in sorted(result, key=lambda k: (order[k[0]], k[1]))]


def build_operation_id(section: Section, route_index: int, route: Route, taken: set[str]) -> str:
    resource, _, action = section.key.rpartition("__")
    resource = re.sub(r"^apiv1", "", resource)
    base = camel(ACTION_NAMES.get(action, action)) + pascal(resource)

    if route_index > 0:
        segments = [s for s in route.path.strip("/").split("/") if not s.startswith(":")]
        parents = (
            segments[: segments.index("relationships")] if "relationships" in segments else segments[:-1]
        )
        if parents:
            base += "For" + "".join(pascal(part) for part in parents)

    candidate, counter = base, 2
    while candidate in taken:
        candidate = f"{base}{counter}"
        counter += 1
    taken.add(candidate)
    return candidate


def build_responses(section: Section, used_errors: set[str]) -> dict:
    status = section.success_status
    success: dict[str, Any] = {"description": SUCCESS_DESCRIPTIONS.get(status, "Successful response")}
    if status != "204":
        schema = "JsonApiCollection" if section.key.endswith("__index") else "JsonApiDocument"
        media: dict[str, Any] = {"schema": {"$ref": f"{SCHEMA_REF}{schema}"}}
        if section.response_example is not None:
            media["example"] = section.response_example
        success["content"] = {CONTENT_TYPE: media}
    responses: dict[str, Any] = {status: success}
    for code in sorted({*section.errors, *GLOBAL_ERRORS}):
        description = section.errors.get(code)
        if code in ERROR_PHRASES and description in (None, ERROR_PHRASES[code]):
            responses[code] = {"$ref": f"{RESPONSE_REF}Error{code}"}
            used_errors.add(code)
        else:
            responses[code] = {"description": description, "content": ERROR_CONTENT}
    return responses


def build_components(used_errors: set[str]) -> dict[str, Any]:
    return {
        "schemas": copy.deepcopy(COMPONENT_SCHEMAS),
        "responses": {
            f"Error{code}": {
                "description": GLOBAL_ERRORS.get(code, ERROR_PHRASES[code]),
                "content": ERROR_CONTENT,
            }
            for code in sorted(used_errors)
        },
        "securitySchemes": {"apiKeyAuth": {"type": "apiKey", "in": "header", "name": "x-api-key"}},
    }


def build_spec(documentation: Documentation, product_version: str, version: str = "") -> dict[str, Any]:
    """Build the OpenAPI document. `version` is filled in later once change detection has run."""
    paths: dict[str, dict[str, Any]] = {}
    used_groups: set[str] = set()
    taken_ids: set[str] = set()
    path_index = PathParamIndex(documentation.sections)
    used_errors: set[str] = set()

    for section in documentation.sections:
        group = documentation.groups.get(section.group_key)
        tag = group.name if group else pascal(re.sub(r"^apiv1", "", section.group_key)) or "General"
        route_paths = [route.path for route in section.routes]
        fallback_summary = next((route.summary for route in section.routes if route.summary), "")
        for index, route in enumerate(section.routes):
            path = to_openapi_path(route.path)
            if route.method in paths.get(path, {}):
                continue
            operation: dict[str, Any] = {
                "operationId": build_operation_id(section, index, route, taken_ids),
                "summary": route.summary or fallback_summary or f"{route.method.upper()} {path}",
                "tags": [tag],
            }
            if section.description:
                operation["description"] = section.description
            operation["parameters"] = build_parameters(section.params, route, route_paths, path_index)
            bulk = (
                section.bulk_create
                and route.method == "post"
                and (not section.bulk_create_nested_only or "/relationships/" in route.path)
            )
            body = build_request_body(section.params, bulk) if route.method in BODY_METHODS else None
            if body:
                operation["requestBody"] = body
            operation["responses"] = build_responses(section, used_errors)
            paths.setdefault(path, {})[route.method] = operation
            used_groups.add(tag)

    if not paths:
        raise ValueError("No API operations were extracted; refusing to emit an empty specification.")

    ordered_paths = {
        path: {method: paths[path][method] for method in METHOD_ORDER if method in paths[path]}
        for path in sorted(paths)
    }
    descriptions = {group.name: group.description for group in documentation.groups.values()}
    tags = [
        {"name": name, **({"description": descriptions[name]} if descriptions.get(name) else {})}
        for name in sorted(used_groups)
    ]

    return {
        "openapi": OPENAPI_VERSION,
        "info": {
            "title": "IT Glue API",
            "version": version,
            PRODUCT_VERSION_KEY: product_version,
            "description": DESCRIPTION,
            "contact": {"name": "ITGlue-OpenAPI", "url": f"{REPOSITORY_URL}/issues"},
        },
        "externalDocs": {"description": "Official IT Glue API documentation", "url": SOURCE_URL},
        "servers": [
            {"url": "https://api.itglue.com", "description": "Default API server"},
            {"url": "https://api.eu.itglue.com", "description": "EU data center"},
            {"url": "https://api.au.itglue.com", "description": "Australia data center"},
        ],
        "tags": tags,
        "paths": ordered_paths,
        "components": build_components(used_errors),
        "security": [{"apiKeyAuth": []}],
    }
