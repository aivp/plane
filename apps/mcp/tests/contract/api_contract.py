"""核对 Django 实际解析结果与本次生成的 OpenAPI 3.0。"""

from jsonschema import Draft7Validator


def normalize(node):
    # OpenAPI 3.0 通过 nullable 表示可空，JSON Schema 通过联合类型表示。
    if isinstance(node, list):
        return [normalize(value) for value in node]
    if not isinstance(node, dict):
        return node
    data = {key: normalize(value) for key, value in node.items()}
    # 对有明确字段列表的结构逐层查漏，保留签名表单等显式动态字典。
    if data.get("type") == "object" and "properties" in data:
        data.setdefault("additionalProperties", False)
    if data.get("nullable") is True:
        return {"anyOf": [data, {"type": "null"}]}
    return data


def check_value(schema, spec, value, name):
    # 保留本地组件引用，只报告字段名与约束，避免输出签名地址和业务数据。
    component = spec
    if "$ref" in spec:
        component = schema["components"]["schemas"][spec["$ref"].split("/")[-1]]
    errors = set()
    if not component or (
        component.get("type") == "object" and not component.get("properties")
        and not isinstance(component.get("additionalProperties"), dict)
    ):
        errors.add(f"{name} 无明确类型")
    validator = Draft7Validator({"components": schema.get("components", {}), **spec})
    for error in validator.iter_errors(value):
        path = ".".join([name, *map(str, error.absolute_path)])
        if error.validator == "additionalProperties":
            for key in error.instance.keys() - error.schema["properties"].keys():
                errors.add(f"{path}.{key} 未声明")
        elif error.validator == "required":
            for key in error.validator_value:
                if key not in error.instance:
                    errors.add(f"{path}.{key} 缺失")
        else:
            errors.add(f"{path} {error.validator}")
    return errors


def differences(schema, step):
    # 路径模板来自本次 Django resolver_match，路径不存在和方法缺失分别定位。
    route = step["route"]
    if route not in schema["paths"]:
        return {"路径未声明"}
    path = schema["paths"][route]
    method = step["method"].lower()
    if method not in path:
        return {"方法未声明"}
    operation = path[method]
    params = {p["name"]: p for p in operation.get("parameters", []) if p["in"] == "query"}
    errors = set()
    for key, value in step["query"].items():
        if key not in params:
            errors.add(f"query.{key} 未声明")
            continue
        # HTTP 查询参数在传输中是字符串，按声明还原基本类型。
        spec = params[key]["schema"]
        if spec.get("type") == "integer" and value.isdigit():
            value = int(value)
        if spec.get("type") == "boolean" and value.lower() in ("true", "false"):
            value = value.lower() == "true"
        errors.update(check_value(schema, spec, value, f"query.{key}"))
    for key, param in params.items():
        if param.get("required") and key not in step["query"]:
            errors.add(f"query.{key} 缺失")

    # 分别检查请求体和实际状态码对应的响应，204 与重定向不要求 JSON 正文。
    request = operation.get("requestBody", {})
    # 不带参数的 POST 在 SDK 中序列化为 {}，有字段时必须逐个匹配。
    if (step["body"] not in (None, {}) or request.get("required")
            or (request and step["body"] is not None)):
        spec = request.get("content", {}).get("application/json", {}).get("schema", {})
        errors.update(check_value(schema, spec, step["body"], "body"))
    status = str(step["status"])
    response = operation["responses"].get(status)
    if response is None:
        errors.add(f"状态 {status} 未声明")
    elif step["response"] is not None or "content" in response:
        spec = response.get("content", {}).get("application/json", {}).get("schema", {})
        errors.update(check_value(schema, spec, step["response"], "response"))
    return errors
