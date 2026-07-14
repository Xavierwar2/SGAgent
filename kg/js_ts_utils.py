from pathlib import Path
from typing import Dict, List, Tuple

from tree_sitter import Language, Parser
from tree_sitter_language_pack import get_language as get_fallback_language


JS_TS_EXTENSIONS = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}
EXCLUDED_DIRS = {
    ".git",
    "node_modules",
    "dist",
    "build",
    "coverage",
    ".next",
    ".turbo",
    ".cache",
}

CLASS_TYPES = {"class_declaration", "abstract_class_declaration"}
FUNCTION_TYPES = {
    "function_declaration",
    "generator_function_declaration",
}
METHOD_TYPES = {
    "method_definition",
    "abstract_method_signature",
    "method_signature",
}
VARIABLE_DECL_TYPES = {"variable_declarator"}
CLASS_FIELD_TYPES = {
    "public_field_definition",
    "field_definition",
    "property_signature",
}
FUNCTION_VALUE_TYPES = {
    "arrow_function",
    "function",
    "function_expression",
    "generator_function",
}
NAME_TYPES = {
    "identifier",
    "property_identifier",
    "private_property_identifier",
}


def _read_text(file_path: str) -> str:
    return Path(file_path).read_text(encoding="utf-8", errors="replace")


def _lang_name(path: Path) -> str:
    if path.suffix.lower() == ".tsx":
        return "tsx"
    if path.suffix.lower() in {".ts"}:
        return "typescript"
    return "javascript"


def get_js_ts_language(language_name: str):
    try:
        if language_name == "javascript":
            import tree_sitter_javascript

            return Language(tree_sitter_javascript.language())
        if language_name == "typescript":
            import tree_sitter_typescript

            return Language(tree_sitter_typescript.language_typescript())
        if language_name == "tsx":
            import tree_sitter_typescript

            return Language(tree_sitter_typescript.language_tsx())
    except ImportError:
        pass

    return get_fallback_language(language_name)


def _parse(code: str, path: Path):
    parser = Parser(get_js_ts_language(_lang_name(path)))
    return parser.parse(code.encode("utf-8"))


def _node_text(node, code: str) -> str:
    return code[node.start_byte:node.end_byte]


def _lines_for(node, lines: List[str]) -> str:
    start = node.start_point.row
    end = node.end_point.row
    return "\n".join(lines[start : end + 1])


def _walk(node):
    yield node
    for child in node.children:
        yield from _walk(child)


def _has_ancestor_type(node, types: set[str]) -> bool:
    parent = node.parent
    while parent is not None:
        if parent.type in types:
            return True
        parent = parent.parent
    return False


def _field(node, name: str):
    try:
        return node.child_by_field_name(name)
    except Exception:
        return None


def _first_named_child(node):
    name = _field(node, "name")
    if name is not None:
        return name
    for child in node.children:
        if child.type in NAME_TYPES:
            return child
    return None


def _name(node, code: str) -> str | None:
    name_node = _first_named_child(node)
    return _node_text(name_node, code) if name_node is not None else None


def _signature(node, code: str, fallback_name: str) -> str:
    text = _node_text(node, code).split("{", 1)[0].strip()
    return text if text else fallback_name


def _params(node, code: str) -> list[dict]:
    params_node = _field(node, "parameters")
    if params_node is None:
        return []
    params = []
    for child in _walk(params_node):
        if child.type == "identifier":
            params.append({"name": _node_text(child, code), "type": None})
    seen = set()
    unique = []
    for param in params:
        if param["name"] not in seen:
            seen.add(param["name"])
            unique.append(param)
    return unique


def _module_fqn(module_prefix: str, *parts: str) -> str:
    return ".".join([module_prefix, *[p for p in parts if p]])


def _method_from_node(node, code: str, lines: List[str], file_path: str, module_prefix: str, class_fqn: str | None = None) -> Dict | None:
    name = _name(node, code)
    if not name:
        return None
    fqn = _module_fqn(module_prefix, name) if class_fqn is None else f"{class_fqn}.{name}"
    modifiers = []
    node_text = _node_text(node, code)
    for modifier in ("async", "static", "export", "default", "public", "private", "protected"):
        if modifier in node_text.split("{", 1)[0].split():
            modifiers.append(modifier)
    return {
        "name": name,
        "full_qualified_name": fqn,
        "absolute_path": file_path,
        "start_line": node.start_point.row + 1,
        "end_line": node.end_point.row + 1,
        "content": _lines_for(node, lines),
        "params": _params(node, code),
        "modifiers": modifiers,
        "signature": _signature(node, code, name),
        "class_name": class_fqn,
        "type": "constructor" if name == "constructor" else "normal",
        "is_class_method": class_fqn is not None,
    }


def _var_from_node(node, code: str, lines: List[str], file_path: str, module_prefix: str, class_fqn: str | None = None) -> Dict | None:
    name = _name(node, code)
    if not name:
        return None
    fqn = _module_fqn(module_prefix, name) if class_fqn is None else f"{class_fqn}.{name}"
    value = _field(node, "value")
    data_type = value.type if value is not None else ""
    return {
        "name": name,
        "full_qualified_name": fqn,
        "absolute_path": file_path,
        "start_line": node.start_point.row + 1,
        "end_line": node.end_point.row + 1,
        "content": _lines_for(node, lines),
        "modifiers": [],
        "data_type": data_type,
        "class_name": class_fqn,
    }


def parse_js_ts_file(file_path: str, module_prefix: str, file_content: str | None = None) -> Tuple[list, list, list, list]:
    if file_content is None:
        file_content = _read_text(file_path)
    lines = file_content.splitlines()
    tree = _parse(file_content, Path(file_path))
    root = tree.root_node

    classes = []
    top_functions = []
    top_variables = []
    class_node_ids = set()

    for node in _walk(root):
        if node.type not in CLASS_TYPES:
            continue
        name = _name(node, file_content)
        if not name:
            continue
        class_node_ids.add(node.id)
        class_fqn = _module_fqn(module_prefix, name)
        superclass = _field(node, "superclass")
        parent_class = _node_text(superclass, file_content).strip() if superclass is not None else None
        methods = []
        constants = []
        for child in _walk(node):
            if child is node:
                continue
            if child.type in METHOD_TYPES:
                method = _method_from_node(child, file_content, lines, file_path, module_prefix, class_fqn)
                if method:
                    methods.append(method)
            elif child.type in CLASS_FIELD_TYPES:
                value = _field(child, "value")
                if value is not None and value.type in FUNCTION_VALUE_TYPES:
                    method = _method_from_node(child, file_content, lines, file_path, module_prefix, class_fqn)
                    if method:
                        methods.append(method)
                else:
                    variable = _var_from_node(child, file_content, lines, file_path, module_prefix, class_fqn)
                    if variable:
                        constants.append(variable)
        classes.append({
            "name": name,
            "full_qualified_name": class_fqn,
            "absolute_path": file_path,
            "start_line": node.start_point.row + 1,
            "end_line": node.end_point.row + 1,
            "content": _lines_for(node, lines),
            "class_type": "normal",
            "parent_class": parent_class,
            "methods": methods,
            "constants": constants,
        })

    for node in _walk(root):
        if _has_ancestor_type(node, CLASS_TYPES):
            continue
        if node.type in FUNCTION_TYPES:
            method = _method_from_node(node, file_content, lines, file_path, module_prefix)
            if method:
                top_functions.append(method)
        elif node.type in VARIABLE_DECL_TYPES:
            value = _field(node, "value")
            if value is not None and value.type in FUNCTION_VALUE_TYPES:
                method = _method_from_node(node, file_content, lines, file_path, module_prefix)
                if method:
                    top_functions.append(method)
            else:
                variable = _var_from_node(node, file_content, lines, file_path, module_prefix)
                if variable:
                    top_variables.append(variable)

    return classes, top_functions, top_variables, lines
