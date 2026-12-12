import pytest

from itglue_openapi.builder import build_spec
from itglue_openapi.parser import Documentation, parse_documentation

BODY = "application/vnd.api+json"


@pytest.fixture
def spec(developer_html):
    return build_spec(parse_documentation(developer_html), "1.118.132", "1.118.132")


def parameters(operation):
    return {(p["in"], p["name"]): p for p in operation["parameters"]}


def test_every_documented_route_becomes_an_operation(spec):
    assert set(spec["paths"]) == {
        "/passwords",
        "/passwords/{id}",
        "/organizations/{organization_id}/relationships/passwords",
        "/exports",
    }
    assert set(spec["paths"]["/passwords"]) == {"get", "post", "delete", "patch"}
    assert set(spec["paths"]["/passwords/{id}"]) == {"get", "patch", "delete"}
    assert set(spec["paths"]["/organizations/{organization_id}/relationships/passwords"]) == {"get", "post"}


def test_operation_ids_are_unique_and_readable(spec):
    ids = [op["operationId"] for item in spec["paths"].values() for op in item.values()]
    assert len(ids) == len(set(ids))
    assert spec["paths"]["/passwords"]["get"]["operationId"] == "listPasswords"
    assert spec["paths"]["/passwords"]["delete"]["operationId"] == "bulkDeletePasswords"
    nested = spec["paths"]["/organizations/{organization_id}/relationships/passwords"]
    assert nested["get"]["operationId"] == "listPasswordsForOrganizations"


def test_summaries_descriptions_and_tags(spec):
    operation = spec["paths"]["/passwords"]["get"]
    assert operation["summary"] == "List or search passwords."
    assert "[sorting](https://example.com/sorting)" in operation["description"]
    assert operation["tags"] == ["Passwords"]
    tags = {tag["name"]: tag.get("description") for tag in spec["tags"]}
    assert set(tags) == {"Passwords", "Exports"}  # Exports has no group section, so it has no description
    assert "login credential" in tags["Passwords"] and tags["Exports"] is None


def test_url_params_are_path_params_only_on_routes_that_contain_them(spec):
    plain = parameters(spec["paths"]["/passwords"]["get"])
    nested = parameters(spec["paths"]["/organizations/{organization_id}/relationships/passwords"]["get"])

    assert ("path", "organization_id") not in plain
    assert ("query", "organization_id") not in plain
    assert nested[("path", "organization_id")]["required"] is True
    assert nested[("path", "organization_id")]["schema"] == {"type": "integer"}


def test_query_parameters_are_typed(spec):
    params = parameters(spec["paths"]["/passwords"]["get"])

    assert ("query", "filter") not in params  # replaced by its filter[...] children
    assert params[("query", "filter[archived]")]["schema"] == {"type": "boolean"}
    assert params[("query", "filter[id]")]["schema"] == {"type": "integer"}
    sort = params[("query", "sort")]
    assert sort["schema"] == {
        "type": "array",
        "items": {"type": "string", "enum": ["name", "-name", "created_at", "-created_at"]},
    }
    assert sort["style"] == "form" and sort["explode"] is False
    assert "`created_at`" in sort["description"]
    assert "Comma separated values" in sort["description"]


def test_non_path_url_param_is_a_query_param(spec):
    params = parameters(spec["paths"]["/passwords"]["post"])
    assert params[("query", "show_password")]["schema"] == {"type": "boolean"}
    assert all(name != "data" for _, name in params)


def post_data(spec, path="/passwords"):
    return spec["paths"][path]["post"]["requestBody"]["content"][BODY]["schema"]["properties"]["data"]


NESTED_PASSWORDS = "/organizations/{organization_id}/relationships/passwords"


def test_request_body_is_built_from_nested_data_params(spec):
    body = spec["paths"]["/passwords"]["post"]["requestBody"]
    schema = body["content"][BODY]["schema"]
    data = post_data(spec)

    assert body["required"] is True and schema["required"] == ["data"]
    assert data["required"] == ["type", "attributes"]
    assert data["properties"]["type"]["enum"] == ["passwords"]
    attributes = data["properties"]["attributes"]
    assert attributes["required"] == ["name", "id"]
    assert attributes["properties"]["name"] == {"type": "string"}
    assert attributes["properties"]["url"] == {"type": "string", "nullable": True, "description": "Login URL"}


def test_bulk_body_is_an_array_of_objects(spec):
    data = spec["paths"]["/passwords"]["delete"]["requestBody"]["content"][BODY]["schema"]["properties"][
        "data"
    ]
    assert data["type"] == "array"
    assert data["items"]["required"] == ["attributes"]
    assert data["items"]["properties"]["attributes"]["properties"]["id"] == {"type": "integer"}


def test_body_documented_without_data_wrapper_is_wrapped(spec):
    operation = spec["paths"]["/exports"]["post"]
    data = operation["requestBody"]["content"][BODY]["schema"]["properties"]["data"]
    assert set(data["properties"]) == {"type", "attributes"}
    assert not any(p["in"] == "query" for p in operation["parameters"])


def test_get_operations_never_have_a_request_body(spec):
    assert "requestBody" not in spec["paths"]["/passwords"]["get"]


def bulk_update_data(spec):
    body = spec["paths"]["/passwords"]["patch"]["requestBody"]
    return body["content"][BODY]["schema"]["properties"]["data"]


def test_array_documented_without_underscore_children_is_an_array(spec):
    data = bulk_update_data(spec)
    assert data["type"] == "array"
    assert "properties" not in data
    assert data["items"]["required"] == ["type", "attributes"]
    assert data["items"]["properties"]["type"]["enum"] == ["passwords"]


def test_items_only_on_arrays(spec):
    def walk(node):
        if isinstance(node, dict):
            if "items" in node:
                assert node.get("type") == "array"
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(spec["paths"])


def test_in_url_or_body_root_param_is_a_query_param(spec):
    operation = spec["paths"]["/passwords"]["patch"]
    flag = parameters(operation)[("query", "copilot_smart_assist")]
    assert flag["schema"] == {"type": "boolean"}
    assert "body root" in flag["description"]
    assert "copilot_smart_assist" not in str(operation["requestBody"])


def test_must_be_a_integer_is_an_integer(spec):
    attributes = bulk_update_data(spec)["items"]["properties"]["attributes"]
    assert attributes["properties"]["id"] == {"type": "integer"}


def test_nested_body_field_with_in_url_type_stays_in_body(spec):
    operation = spec["paths"]["/passwords"]["post"]
    assert all(p["name"] != "data[attributes][id]" for p in operation["parameters"])
    data = post_data(spec)
    assert data["properties"]["attributes"]["properties"]["id"] == {"type": "integer"}


def test_documented_success_status_is_used(spec):
    responses = spec["paths"]["/passwords/{id}"]["delete"]["responses"]
    assert responses["204"] == {"description": "No Content"}
    assert "200" not in responses
    assert "200" in spec["paths"]["/passwords"]["get"]["responses"]


def test_undocumented_path_params_reuse_documented_schema(spec):
    for method in ("get", "patch", "delete"):
        params = parameters(spec["paths"]["/passwords/{id}"][method])
        assert params[("path", "id")]["schema"] == {"type": "integer"}


def test_nested_only_url_param_is_dropped_without_nested_route(spec):
    assert ("query", "organization_id") not in parameters(spec["paths"]["/passwords"]["patch"])


def test_hash_or_file_is_an_object(spec):
    attachment = post_data(spec, "/exports")["properties"]["attributes"]["properties"]["attachment"]
    assert attachment["type"] == "object"


def test_param_description_keeps_code_examples(spec):
    attachment = post_data(spec, "/exports")["properties"]["attributes"]["properties"]["attachment"]
    assert "```" in attachment["description"]
    assert '"file_name": "test.png"' in attachment["description"]
    assert "<Base64>" in attachment["description"]


def test_bulk_create_accepts_an_array(spec):
    data = post_data(spec, NESTED_PASSWORDS)
    assert data["oneOf"][1]["type"] == "array"
    assert data["oneOf"][1]["items"] == data["oneOf"][0]
    assert "oneOf" not in post_data(spec, "/exports")


def test_nested_only_bulk_create_keeps_the_top_level_route_single(spec):
    # "Use the nested relationships route to add multiple passwords ... in bulk."
    assert post_data(spec)["type"] == "object"
    assert post_data(spec) == post_data(spec, NESTED_PASSWORDS)["oneOf"][0]


def test_dropped_hash_descriptions_reach_children(spec):
    params = parameters(spec["paths"]["/passwords"]["get"])
    assert params[("query", "filter[range][id]")]["schema"] == {"type": "string"}
    assert "2, 10" in params[("query", "filter[range][id]")]["description"]
    assert "Comma separated values" in params[("query", "filter[id]")]["description"]
    assert params[("query", "filter[archived]")]["schema"] == {"type": "boolean"}
    assert params[("query", "filter[id]")]["schema"] == {"type": "integer"}


def test_global_auth_and_rate_limit_responses(spec):
    for item in spec["paths"].values():
        for operation in item.values():
            assert {"403", "429"} <= set(operation["responses"])


def test_error_responses_are_collected(spec):
    responses = spec["paths"]["/passwords"]["get"]["responses"]
    assert responses["401"] == {"$ref": "#/components/responses/Error401"}
    assert responses["404"] == {"$ref": "#/components/responses/Error404"}
    assert "200" in responses


def test_responses_use_components(spec):
    operation = spec["paths"]["/passwords"]["get"]
    schema = operation["responses"]["200"]["content"][BODY]["schema"]
    assert schema == {"$ref": "#/components/schemas/JsonApiCollection"}
    assert operation["responses"]["429"] == {"$ref": "#/components/responses/Error429"}
    assert spec["components"]["responses"]["Error401"]["description"] == "Unauthorized"
    assert set(spec["components"]["schemas"]) >= {"JsonApiResource", "JsonApiDocument", "JsonApiErrors"}
    show = spec["paths"]["/passwords/{id}"]["get"]["responses"]["200"]
    assert show["content"][BODY]["schema"] == {"$ref": "#/components/schemas/JsonApiDocument"}


def test_response_example_is_attached(spec):
    content = spec["paths"]["/passwords"]["get"]["responses"]["200"]["content"][BODY]
    assert content["example"] == {"data": []}


def test_pagination_bounds(spec):
    params = parameters(spec["paths"]["/passwords"]["get"])
    assert params[("query", "page[size]")]["schema"] == {"type": "integer", "minimum": 1, "maximum": 1000}
    assert params[("query", "page[number]")]["schema"] == {"type": "integer", "minimum": 1, "maximum": 5}


def test_empty_subtitle_reuses_section_summary(spec):
    nested = spec["paths"]["/organizations/{organization_id}/relationships/passwords"]
    assert nested["post"]["summary"] == "Create a password."


def test_contact_is_declared(spec):
    assert spec["info"]["contact"]["url"].endswith("/issues")


def test_spec_is_stable_between_runs(developer_html):
    first = build_spec(parse_documentation(developer_html), "1.0.0")
    second = build_spec(parse_documentation(developer_html), "1.0.0")
    assert first == second


def test_rejects_pages_without_api_operations():
    with pytest.raises(ValueError, match="No API operations"):
        build_spec(Documentation(), "1.0.0")


def test_spec_is_valid_openapi(spec):
    validator = pytest.importorskip("openapi_spec_validator")
    validator.validate(spec)
