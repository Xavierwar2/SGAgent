import os
import warnings
import json
import ast
import inspect
import builtins
from pathlib import Path
from collections import namedtuple
import chardet
from tqdm import tqdm
from pygments.lexers import guess_lexer_for_filename
from pygments.token import Token
from pygments.util import ClassNotFound
from tree_sitter import Language, Parser
from tree_sitter_language_pack import get_language as get_ts_language
from grep_ast import filename_to_lang
from kg.utils import create_structure
from kg.js_ts_utils import EXCLUDED_DIRS, JS_TS_EXTENSIONS, get_js_ts_language

# Suppress tree-sitter future warnings
warnings.simplefilter("ignore", category=FutureWarning)

# Tag tuple for storing code tags
Tag = namedtuple("Tag", "rel_fname fname line name kind category info")
SOURCE_EXTENSIONS = {".py", *JS_TS_EXTENSIONS}

class CodeGraph:
    def __init__(self, root=None, structure=None):
        if not root:
            root = os.getcwd()
        self.root = root

        # Use provided structure or build new one (no longer dump to kg.json)
        if structure is not None:
            self.structure = structure
        else:
            self.structure = create_structure(self.root)

        # Ensure structure is wrapped under root folder name
        if not isinstance(self.structure, dict) or os.path.basename(self.root) not in self.structure:
            self.structure = {os.path.basename(self.root): self.structure}

    def get_rel_fname(self, fname):
        return os.path.relpath(fname, self.root)

    def get_mtime(self, fname):
        try:
            return os.path.getmtime(fname)
        except FileNotFoundError:
            return None

    def std_proj_funcs(self, code, fname):
        std_funcs, std_libs = [], []
        tree = ast.parse(code)
        lines = code.split('\n')

        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                stmt = lines[node.lineno - 1].strip()
                try:
                    exec(stmt)
                except Exception:
                    continue
                names = []
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                else:
                    names = [alias.name for alias in node.names]

                for name in names:
                    std_libs.append(name)
                    member = name if name not in builtins.__dict__ else builtins
                    std_funcs.extend([n for n, m in inspect.getmembers(eval(member)) if callable(m)])

        return std_funcs, std_libs

    def get_tags(self, fname, rel_fname):
        if self.get_mtime(fname) is None:
            return []
        return list(self.get_tags_raw(fname, rel_fname))

    def get_tags_raw(self, fname, rel_fname):
        # Load structure info for this file
        parts = rel_fname.split(os.sep)
        subtree = self.structure.get(os.path.basename(self.root), {})
        for part in parts:
            subtree = subtree.get(part, {}) if isinstance(subtree, dict) else {}

        # Read code with encoding detection
        with open(fname, 'rb') as f:
            raw = f.read()
        try:
            code = raw.decode('utf-8')
        except UnicodeDecodeError:
            # 检测编码并解码，失败字节替换
            detect = chardet.detect(raw)
            enc = detect.get('encoding') or 'latin-1'
            code = raw.decode(enc, errors='replace')

        lines = code.splitlines()

        # Parse with tree-sitter (with error handling for compatibility issues)
        try:
            lang = filename_to_lang(fname)
            suffix = Path(fname).suffix.lower()
            if not lang and suffix in JS_TS_EXTENSIONS:
                lang = "tsx" if suffix == ".tsx" else "typescript" if suffix == ".ts" else "javascript"
            if not lang:
                return

            # Get language and create parser
            ts_lang = get_js_ts_language(lang) if suffix in JS_TS_EXTENSIONS else get_ts_language(lang)
            parser = Parser(ts_lang)
            tree = parser.parse(code.encode('utf-8'))
        except (TypeError, Exception) as e:
            # tree-sitter library compatibility issue, skip tree-sitter parsing
            # This means CALLS and REFERENCES relations won't be available
            print(f"Warning: tree-sitter parsing failed for {fname}: {e}")
            return

        # Filter standard library functions for Python. Non-Python parsing should not execute imports.
        if Path(fname).suffix.lower() == ".py":
            try:
                std_funcs, std_libs = self.std_proj_funcs(code, fname)
            except Exception:
                std_funcs, std_libs = [], []
        else:
            std_funcs, std_libs = [], []

        # Capture definitions and references
        try:
            suffix = Path(fname).suffix.lower()
            if suffix in JS_TS_EXTENSIONS:
                query_text = """
                    (class_declaration name: [(type_identifier) (identifier)] @name.definition.class)
                    (function_declaration name: (identifier) @name.definition.function)
                    (method_definition name: [(property_identifier) (identifier)] @name.definition.function)
                    (variable_declarator name: (identifier) @name.definition.function
                        value: [(arrow_function) (function)])
                    (call_expression function: [(identifier) @name.reference.call
                                                (member_expression property: (property_identifier) @name.reference.call)])
                    (new_expression constructor: [(identifier) @name.reference.class
                                                  (member_expression property: (property_identifier) @name.reference.class)])
                """
            else:
                query_text = """
                    (class_definition name: (identifier) @name.definition.class)
                    (function_definition name: (identifier) @name.definition.function)
                    (call function: [(identifier) @name.reference.call
                                      (attribute attribute: (identifier) @name.reference.call)])
                """
            query = ts_lang.query(query_text)
            captures = query.captures(tree.root_node)
        except Exception as e:
            print(f"Warning: query failed for {fname}: {e}")
            return
        saw = set()
        # captures is a dict: {capture_name: [nodes]}
        for capture_name, nodes in captures.items():
            kind = 'def' if 'definition' in capture_name else 'ref'
            saw.add(kind)

            for node in nodes:
                name = node.text.decode('utf-8')
                if name in std_funcs or name in std_libs or name in dir(builtins):
                    continue

                category = 'class' if 'class' in capture_name else 'function'
                info = ''
                line_nums = [node.start_point.row, node.end_point.row]

                yield Tag(rel_fname, fname, line_nums, name, kind, category, info)

        # Fallback: if no definitions found but refs exist, or vice versa, skip
        if 'ref' in saw or 'def' not in saw:
            return

        # Pygments fallback to capture tokens
        try:
            lexer = guess_lexer_for_filename(fname, code)
        except ClassNotFound:
            return

        tokens = [t[1] for t in lexer.get_tokens(code) if t[0] in Token.Name]
        for name in tokens:
            yield Tag(rel_fname, fname, -1, name, 'ref', 'function', '')

    def find_src_files(self, directory):
        files = []
        for entry in os.scandir(directory):
            if entry.is_file() and Path(entry.name).suffix.lower() in SOURCE_EXTENSIONS:
                files.append(entry.path)
            elif entry.is_dir() and entry.name not in EXCLUDED_DIRS:
                files.extend(self.find_src_files(entry.path))
        return files

    def find_files(self, paths):
        source_files = []
        for path in paths:
            path_str = str(path)
            if os.path.isdir(path_str):
                source_files.extend(self.find_src_files(path_str))
            elif Path(path_str).suffix.lower() in SOURCE_EXTENSIONS:
                source_files.append(path_str)
        return source_files

def run(dir_name: str, structure=None):
    """
    构建 tags 数据，不再写入 tags.json，直接返回 tags 列表

    Args:
        dir_name: 项目目录
        structure: 可选的预构建的结构数据

    Returns:
        tuple: (structure, all_tags) - 结构数据和标签列表
    """
    cg = CodeGraph(root=dir_name, structure=structure)
    source_files = cg.find_files([dir_name])

    def collect_tags(fname):
        rel = cg.get_rel_fname(fname)
        return cg.get_tags(fname, rel)

    all_tags = []
    for f in tqdm(source_files, desc="Processing files one by one"):
        try:
            tags = collect_tags(f)
            all_tags.extend(tags)
        except Exception as e:
            print(f"Error on {f}: {e}")

    print(f"🚀 Successfully constructed structure and tags for {Path(dir_name).resolve()}")
    return cg.structure, all_tags

if __name__ == '__main__':
    import sys
    run(sys.argv[1])


