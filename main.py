import io
import json
from pathlib import Path
from contextlib import redirect_stdout
import os
import subprocess
from langgraph.errors import GraphRecursionError
from langchain_openai import ChatOpenAI
from langchain_core.messages import HumanMessage


from prompt import locator_template, suggester_template, fixer_template
from router.router import is_tool_result_message
from script.reset import checkout_to_base_commit
from utils.logging import set_api_stats_file
from utils.logger import Logger
from utils.dataset_loader import (
    get_instance,
    get_org_name,
    get_pr_number,
    get_problem_statement,
    get_repo_name,
    load_instances,
    normalize_instance_id,
    resolve_repo_path,
)
from settings import settings
from utils.predictions import completed_instance_ids, upsert_prediction


def _require_instance_id() -> str:
    instance_id = (settings.INSTANCE_ID or "").strip()
    if instance_id:
        settings.INSTANCE_ID = instance_id
        return instance_id

    message = "INSTANCE_ID is required when running main.py directly."
    if settings.DATASET_PATH:
        try:
            instances = [normalize_instance_id(item) for item in load_instances(settings.DATASET_PATH)]
        except Exception as e:
            raise SystemExit(f"{message}\nFailed to read DATASET_PATH={settings.DATASET_PATH}: {e}") from e

        if not instances:
            raise SystemExit(f"{message}\nDATASET_PATH={settings.DATASET_PATH} does not contain any instances.")

        preview = "\n".join(f"  - {id}" for id in instances[:10])
        more = f"\n  ... and {len(instances) - 10} more" if len(instances) > 10 else ""
        raise SystemExit(
            f"{message}\n"
            f"Set INSTANCE_ID to one of the dataset ids, for example:\n"
            f"  $env:INSTANCE_ID='{instances[0]}'\n"
            f"  uv run main.py\n"
            f"Or process all {len(instances)} dataset instances with:\n"
            f"  uv run run_batch.py\n"
            f"Available ids:\n{preview}{more}"
        )

    raise SystemExit(
        f"{message}\n"
        "Set INSTANCE_ID in .env or the environment, or run uv run run_batch.py with a pending.txt file."
    )

def _get_problem_statement_by_instance_id(id):
    item = get_instance(id, settings.DATASET_PATH or None)
    return get_problem_statement(item) if item else None


def _get_project_name(instance_id: str) -> str:
    if settings.PROJECT_NAME:
        return settings.PROJECT_NAME
    item = get_instance(instance_id, settings.DATASET_PATH or None)
    return get_repo_name(item) if item else instance_id.split("__", 1)[0]


def _get_dataset_item(instance_id: str):
    return get_instance(instance_id, settings.DATASET_PATH or None)


def _get_repo_path(instance_id: str, project_name: str) -> Path:
    item = _get_dataset_item(instance_id)
    return resolve_repo_path(
        item,
        settings.DATASET_PATH or None,
        settings.REPO_PATH or None,
        settings.TEST_BED or None,
        project_name,
    )


def _default_output_jsonl() -> Path:
    item = _get_dataset_item(INSTANCE_ID)
    repo_name = get_repo_name(item) if item else PROJECT_NAME
    return logs_dir / ROUND / f"{repo_name}_generated.jsonl"


def _prediction_output_path() -> Path:
    return Path(settings.OUTPUT_JSONL).expanduser() if settings.OUTPUT_JSONL else _default_output_jsonl()


def _append_output_jsonl(diff: str) -> None:
    if not diff.strip():
        return

    item = _get_dataset_item(INSTANCE_ID)
    if item:
        record = {
            "org": get_org_name(item),
            "repo": get_repo_name(item),
            "number": int(get_pr_number(item)) if get_pr_number(item) and get_pr_number(item).isdigit() else get_pr_number(item),
            "fix_patch": diff,
        }
    else:
        record = {
            "org": INSTANCE_ID.split("__", 1)[0],
            "repo": PROJECT_NAME,
            "number": INSTANCE_ID.rsplit("-", 1)[-1],
            "fix_patch": diff,
        }

    output_jsonl = _prediction_output_path()
    upsert_prediction(output_jsonl, record)
    logger.log("info", f"Saved generated patch to {output_jsonl}")
    print(f"Saved generated patch to {output_jsonl}")


def _save_current_patch(repo_root: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(repo_root), "diff"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            check=False,
        )
    except Exception as e:
        logger.log("error", f"Failed to collect git diff: {e}")
        return ""

    if result.stderr.strip():
        logger.log("warning", f"git diff stderr: {result.stderr.strip()}")
    if result.returncode != 0:
        logger.log("error", f"git diff failed with exit code {result.returncode}: {result.stderr.strip()}")
        return ""

    diff = result.stdout
    if not diff.strip():
        patch_json = logs_dir / ROUND / f"{INSTANCE_ID}_{timestamp}.json"
        if patch_json.exists():
            try:
                data = json.loads(patch_json.read_text(encoding="utf-8"))
                combined = data.get("combined_diffs", {})
                diff = (
                    combined.get("raw_patch")
                    or combined.get("variant_0")
                    or next((value for value in combined.values() if value), "")
                )
            except Exception as e:
                logger.log("error", f"Failed to read generated patch JSON: {e}")

    if not diff.strip():
        logger.log("error", "No generated diff; skipping empty patch file.")
        return ""

    patch_dir = logs_dir / ROUND / "patches"
    patch_dir.mkdir(parents=True, exist_ok=True)
    patch_file = patch_dir / f"{INSTANCE_ID}_{timestamp}.patch"
    patch_file.write_text(diff, encoding="utf-8")
    logger.log("info", f"Saved patch to {patch_file}")
    print(f"Saved patch to {patch_file}")
    return diff

# 检查是否禁用知识图谱。JSONL 多语言数据集默认使用文件检索，避免 Python KG 误导 TS/JS 仓库。
disable_kg_env = os.environ.get("DISABLE_KG")
if disable_kg_env is None and settings.DISABLE_KG:
    disable_kg_env = settings.DISABLE_KG
if disable_kg_env is None:
    DISABLE_KG = bool(settings.DATASET_PATH) and Path(settings.DATASET_PATH).suffix.lower() == ".jsonl"
else:
    DISABLE_KG = disable_kg_env.lower() == "true"
MODEL_TYPE = settings.openai_model or "claude-sonnet-4-20250514"
ROUND = settings.ROUND

# Use settings for project configuration
TEST_BED = settings.TEST_BED
INSTANCE_ID = _require_instance_id()
PROJECT_NAME = _get_project_name(INSTANCE_ID)
settings.PROJECT_NAME = PROJECT_NAME
REPO_PATH = _get_repo_path(INSTANCE_ID, PROJECT_NAME)
settings.REPO_PATH = str(REPO_PATH)
PROBLEM_STATEMENT = _get_problem_statement_by_instance_id(INSTANCE_ID) or settings.PROBLEM_STATEMENT

print("========ISEA Settings========")
print(f"{TEST_BED}")
print(f"{PROJECT_NAME}")
print(f"{REPO_PATH}")
print(f"{INSTANCE_ID}")
print(f"DISABLE_KG: {DISABLE_KG}")
print("=============================")
llm = ChatOpenAI(
    model=MODEL_TYPE,
    temperature=0.0,
    api_key=settings.openai_api_key,
    base_url=settings.openai_base_url,
    extra_body={"enable_thinking": False},
)

# Setup logging
base_dir = str(REPO_PATH.parent)
project_name = REPO_PATH.name
timestamp = settings.timestamp
logs_dir = Path(__file__).parent / "logs"
logger = Logger(logs_dir / ROUND, f"{INSTANCE_ID}_{timestamp}.log")
api_stats_file = logs_dir / ROUND / f"{INSTANCE_ID}_{timestamp}_api_stats.json"
set_api_stats_file(str(api_stats_file))


def get_default_tools():
    """Get default tools"""
    # 一次性导入所有工具
    from tools.retriever_tools import (
        explore_directory,
        analyze_file_structure,
        find_files_containing,
        get_code_relationships,
        find_methods_by_name,
        extract_complete_method,
        find_class_constructor,
        list_class_attributes,
        show_file_imports,
        find_variable_usage,
        find_all_variables_named,
        read_file_lines,
        search_code_with_context,
        execute_shell_command_with_validation,
    )

    if DISABLE_KG:
        return [
            explore_directory,
            show_file_imports,
            read_file_lines,
            search_code_with_context,
            execute_shell_command_with_validation,
        ]
    else:
        return [
            explore_directory,
            analyze_file_structure,
            find_files_containing,
            get_code_relationships,
            find_methods_by_name,
            extract_complete_method,
            find_class_constructor,
            list_class_attributes,
            show_file_imports,
            find_variable_usage,
            find_all_variables_named,
            read_file_lines,
            search_code_with_context,
            execute_shell_command_with_validation,
        ]


def main():
    output_jsonl = _prediction_output_path()
    if not settings.RERUN_EXISTING and INSTANCE_ID in completed_instance_ids(output_jsonl):
        print(f"SKIP Already generated patch for {INSTANCE_ID}: {output_jsonl}")
        return

    from workflow.graph import create_workflow

    print("Starting ISEA")
    print("-" * 60)
    dir_name = REPO_PATH
    checkout_to_base_commit(INSTANCE_ID, dir_name)

    # 不再需要 Neo4j 相关操作，知识图谱在 retriever_tools.py 中按需构建


    # Get tools
    locator_tools = get_default_tools()
    suggester_tools = get_default_tools()
    fixer_tools = get_default_tools()

    # Create workflow
    try:
        workflow = create_workflow(
            llm=llm,
            locator_tools=locator_tools,
            suggester_tools=suggester_tools,
            fixer_tools=fixer_tools,
            locator_template=locator_template,
            suggester_template=suggester_template,
            fixer_template=fixer_template,
            base_dir=base_dir,
            project_name=project_name,
        )

        graph = workflow.compile()
        print("Workflow created successfully")

    except Exception as e:
        print(f"Failed to create workflow: {e}")
        raise

    # Initialize state
    initial_state = {
        "messages": [
            HumanMessage(content="Try to find and repair the bug in the project.")
        ],
        "initial_failure": None,
        "location": None,
        "locations": None,
        "suggestion": "",
        "suggest_count": 0,
        "fix_count": 0,
        "patch": "",
        "ready_to_locate": False,
        "ready_to_fix": False,
        "summary": "",
        "invoker": "",
        "next": "Locator",
        "failed_location": [],
        "update_num": 1,
        "location_content": "",
        "problem_statement": PROBLEM_STATEMENT,
    }

    # Run the workflow
    workflow_completed = False
    try:
        print("Starting workflow execution...")
        events = graph.stream(initial_state, {"recursion_limit": 150})

        for s in events:
            for a in s:
                # Special handling for summarize node
                if a == "summarize":
                    if "summary" in s[a]:
                        summary_text = s[a]["summary"]
                        logger.log("info", "=" * 32 + " Summarize " + "=" * 32)
                        logger.log("info", f"Summary: {summary_text[:500]}..." if len(summary_text) > 500 else f"Summary: {summary_text}")
                        logger.log("info", "=" * 80 + "\n")
                    continue

                if "messages" in s[a].keys():
                    results = ""
                    if len(s[a]["messages"]) == 0:
                        continue  # Skip empty message lists
                    if "update_num" in s[a].keys():
                        messages = s[a]["messages"][s[a]["update_num"] * (-1) :]
                    else:
                        messages = s[a]["messages"][-1:]

                    for message in messages:
                        if isinstance(message, tuple):
                            results += str(message)
                        else:
                            with io.StringIO() as buf, redirect_stdout(buf):
                                if message != "":
                                    if is_tool_result_message(message):
                                        print(f"   {message.content}")
                                    else:
                                        message.pretty_print()
                                results += buf.getvalue()

                    logger.log("info", results + "\n")

            

        workflow_completed = True

    except GraphRecursionError:
        logger.log("error", "Recursion limit reached before workflow completion.")
        raise
        

    except Exception as e:
        import traceback
        error_details = traceback.format_exc()
        print(f"Error during workflow execution: {e}")
        print(f"Error type: {type(e).__name__}")
        print(f"Full traceback:\n{error_details}")
        logger.log("error", f"Workflow execution failed: {type(e).__name__}: {e}")
        logger.log("error", f"Full traceback:\n{error_details}")
        raise

    finally:
        if workflow_completed:
            diff = _save_current_patch(dir_name)
            if not diff.strip():
                raise RuntimeError("Workflow completed without generating a patch")
            _append_output_jsonl(diff)
            print("ISEA execution completed")
        else:
            logger.log("error", "Execution failed; no prediction was exported.")


if __name__ == "__main__":
    main()
