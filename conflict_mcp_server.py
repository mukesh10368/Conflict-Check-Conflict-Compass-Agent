import os
import re
import json
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP


# -------------------------------------------------
# Base configuration
# -------------------------------------------------

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

ENV_PATH = os.path.join(BASE_DIR, ".env")
load_dotenv(ENV_PATH)

mcp = FastMCP("conflict-check")

QUERY_MATRIX_PATH = os.getenv(
    "MCP_QUERY_MATRIX_PATH",
    os.path.join(
        BASE_DIR,
        "data",
        "ConflictCheck_SQL_Query_Matrix_with_SampleData.xlsx"
    )
)

SCHEMA_FILE_PATH = os.getenv(
    "MCP_SCHEMA_FILE_PATH",
    os.path.join(
        BASE_DIR,
        "data",
        "ConflictCheck_Schema_and_Linkage_v2.xlsx"
    )
)

DRY_RUN = os.getenv("MCP_DRY_RUN", "true").strip().lower() == "true"


# -------------------------------------------------
# Utility helpers
# -------------------------------------------------

def normalize_col_name(col: str) -> str:
    return str(col).strip().lower().replace(" ", "_").replace("-", "_")


def clean_text(value: Any) -> str:
    if value is None:
        return ""

    try:
        if pd.isna(value):
            return ""
    except Exception:
        pass

    return str(value).strip()


def make_json_safe(value: Any) -> Any:
    """
    Convert pandas/numpy values into JSON-safe Python values.
    """

    if value is None:
        return None

    try:
        if pd.isna(value):
            return None
    except Exception:
        pass

    if hasattr(value, "item"):
        try:
            return value.item()
        except Exception:
            pass

    return value


def load_excel_all_sheets(path: str) -> Dict[str, pd.DataFrame]:
    if not os.path.exists(path):
        raise FileNotFoundError(f"File not found: {path}")

    sheets = pd.read_excel(path, sheet_name=None, engine="openpyxl")

    cleaned = {}

    for sheet_name, df in sheets.items():
        df = df.copy()
        df.columns = [normalize_col_name(c) for c in df.columns]
        cleaned[sheet_name] = df

    return cleaned

from typing import List, Optional

import pandas as pd

def find_column(df: pd.DataFrame, candidates: List[str]) -> Optional[str]:
    normalized_candidates = [normalize_col_name(c) for c in candidates]
    normalized_columns = {
        normalize_col_name(col): col
        for col in df.columns
    }
    for candidate in normalized_candidates:
        if candidate in normalized_columns:
            return normalized_columns[candidate]
    for candidate in normalized_candidates:
        for norm_col, original_col in normalized_columns.items():
            if candidate in norm_col or norm_col in candidate:
                return original_col
    return None
 

def get_query_matrix_df() -> pd.DataFrame:
    """
    Pick the best sheet from the query matrix workbook.
    The best sheet is the one that looks most like it contains SQL/query metadata.
    """

    sheets = load_excel_all_sheets(QUERY_MATRIX_PATH)

    best_df = None
    best_score = -1

    sql_keywords = [
        "sql",
        "query",
        "parameter",
        "objective",
        "section",
        "report",
        "fabric"
    ]

    for sheet_name, df in sheets.items():
        score = 0
        cols_joined = " ".join(df.columns)

        for keyword in sql_keywords:
            if keyword in cols_joined:
                score += 1

        if score > best_score:
            best_score = score
            best_df = df.copy()

    if best_df is None or best_df.empty:
        raise ValueError("No usable sheet found in query matrix Excel.")

    return best_df


def get_schema_summary() -> Dict[str, Any]:
    if not os.path.exists(SCHEMA_FILE_PATH):
        return {
            "schema_file_available": False,
            "message": f"Schema file not found at {SCHEMA_FILE_PATH}"
        }

    sheets = load_excel_all_sheets(SCHEMA_FILE_PATH)

    summary = {
        "schema_file_available": True,
        "schema_file_path": SCHEMA_FILE_PATH,
        "sheets": []
    }

    for sheet_name, df in sheets.items():
        summary["sheets"].append({
            "sheet_name": sheet_name,
            "row_count": int(len(df)),
            "columns": list(df.columns)
        })

    return summary


# -------------------------------------------------
# Query catalog helpers
# -------------------------------------------------

def build_query_catalog() -> List[Dict[str, Any]]:
    df = get_query_matrix_df()

    section_col = find_column(df, [
        "Report Section",
        "Section",
        "ReportSection",
        "Report Area",
        "Output Section"
    ])

    objective_col = find_column(df, [
        "Query Objective",
        "Objective",
        "Purpose",
        "Requirement",
        "Data Requirement"
    ])

    sql_col = find_column(df, [
        "Parameterized SQL",
        "SQL Query",
        "SQL",
        "Query",
        "Fabric SQL"
    ])

    parameter_col = find_column(df, [
        "Parameters",
        "Required Parameters",
        "Input Parameters",
        "Sample Input Values",
        "Sample Inputs"
    ])

    if sql_col is None:
        raise ValueError(
            f"Could not find SQL column in Excel. Available columns: {list(df.columns)}"
        )

    catalog = []

    for idx, row in df.iterrows():
        sql_text = clean_text(row.get(sql_col, ""))

        if not sql_text:
            continue

        query_id = f"Q{idx + 1:03d}"

        section = clean_text(row.get(section_col, "")) if section_col else ""
        objective = clean_text(row.get(objective_col, "")) if objective_col else ""
        parameters = clean_text(row.get(parameter_col, "")) if parameter_col else ""

        catalog.append({
            "query_id": query_id,
            "section": section,
            "objective": objective,
            "parameters_raw": parameters,
            "sql": sql_text
        })

    return catalog


def get_query_by_id(query_id: str) -> Dict[str, Any]:
    catalog = build_query_catalog()

    for item in catalog:
        if item["query_id"].lower() == query_id.lower():
            return item

    available = [x["query_id"] for x in catalog]

    raise ValueError(
        f"Query ID not found: {query_id}. Available IDs: {available}"
    )


# -------------------------------------------------
# SQL safety and parameter helpers
# -------------------------------------------------

def is_safe_select_sql(sql: str) -> bool:
    sql_clean = sql.strip().lower()

    blocked_keywords = [
        "insert ",
        "update ",
        "delete ",
        "drop ",
        "truncate ",
        "alter ",
        "merge ",
        "create ",
        "exec ",
        "execute ",
        "grant ",
        "revoke "
    ]

    if not sql_clean.startswith("select") and not sql_clean.startswith("with"):
        return False

    for keyword in blocked_keywords:
        if keyword in sql_clean:
            return False

    return True


def extract_sql_parameters(sql: str) -> List:
    """
    Supports parameters written like:

    @client_name
    :client_name
    {client_name}
    """

    found = set()

    for p in re.findall(r"@([A-Za-z_][A-Za-z0-9_]*)", sql):
        found.add(p)

    for p in re.findall(r":([A-Za-z_][A-Za-z0-9_]*)", sql):
        found.add(p)

    for p in re.findall(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", sql):
        found.add(p)

    return sorted(found)


def convert_sql_to_pyodbc(sql: str, params: Dict[str, Any]) -> Tuple[str, List[Any]]:
    """
    Converts named parameters into ? placeholders.

    Example:

    WHERE ClientName = @client_name

    becomes:

    WHERE ClientName = ?
    """

    ordered_values = []

    def replace_at(match):
        name = match.group(1)
        if name not in params:
            raise ValueError(f"Missing required parameter: {name}")
        ordered_values.append(params[name])
        return "?"

    def replace_colon(match):
        name = match.group(1)
        if name not in params:
            raise ValueError(f"Missing required parameter: {name}")
        ordered_values.append(params[name])
        return "?"

    def replace_brace(match):
        name = match.group(1)
        if name not in params:
            raise ValueError(f"Missing required parameter: {name}")
        ordered_values.append(params[name])
        return "?"

    sql = re.sub(r"@([A-Za-z_][A-Za-z0-9_]*)", replace_at, sql)
    sql = re.sub(r":([A-Za-z_][A-Za-z0-9_]*)", replace_colon, sql)
    sql = re.sub(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", replace_brace, sql)

    return sql, ordered_values


# -------------------------------------------------
# Database connection and execution
# -------------------------------------------------

def get_db_connection() -> Any:
    """
    Lazily import pyodbc only when a live DB connection is needed.
    If MCP_DRY_RUN=true, pyodbc is not required.
    """

    try:
        import pyodbc
    except ImportError as exc:
        raise RuntimeError(
            "pyodbc is not installed. Install it using 'pip install pyodbc' "
            "and ensure the correct ODBC driver is installed, or keep "
            "MCP_DRY_RUN=true."
        ) from exc

    driver = os.getenv("DB_DRIVER", "ODBC Driver 18 for SQL Server")
    server = os.getenv("DB_SERVER", "")
    database = os.getenv("DB_DATABASE", "")
    auth_mode = os.getenv("DB_AUTH_MODE", "sql").strip().lower()
    encrypt = os.getenv("DB_ENCRYPT", "yes")
    trust_cert = os.getenv("DB_TRUST_CERTIFICATE", "yes")

    if not server or not database:
        raise ValueError("DB_SERVER and DB_DATABASE must be set in .env")

    if auth_mode == "sql":
        username = os.getenv("DB_USERNAME", "")
        password = os.getenv("DB_PASSWORD", "")

        if not username or not password:
            raise ValueError("DB_USERNAME and DB_PASSWORD must be set for sql auth.")

        conn_str = (
            f"DRIVER={{{driver}}};"
            f"SERVER={server};"
            f"DATABASE={database};"
            f"UID={username};"
            f"PWD={password};"
            f"Encrypt={encrypt};"
            f"TrustServerCertificate={trust_cert};"
        )

    elif auth_mode == "aad_interactive":
        conn_str = (
            f"DRIVER={{{driver}}};"
            f"SERVER={server};"
            f"DATABASE={database};"
            f"Authentication=ActiveDirectoryInteractive;"
            f"Encrypt={encrypt};"
            f"TrustServerCertificate={trust_cert};"
        )

    elif auth_mode == "aad_msi":
        conn_str = (
            f"DRIVER={{{driver}}};"
            f"SERVER={server};"
            f"DATABASE={database};"
            f"Authentication=ActiveDirectoryMsi;"
            f"Encrypt={encrypt};"
            f"TrustServerCertificate={trust_cert};"
        )

    else:
        raise ValueError(
            "Unsupported DB_AUTH_MODE. Use sql, aad_interactive, or aad_msi."
        )

    return pyodbc.connect(conn_str)


def execute_query(
    sql: str,
    params: Dict[str, Any],
    max_rows: int = 100
) -> Dict[str, Any]:

    if not is_safe_select_sql(sql):
        raise ValueError(
            "Blocked unsafe SQL. Only SELECT / WITH read-only queries are allowed."
        )

    required_params = extract_sql_parameters(sql)

    missing = [p for p in required_params if p not in params]

    if missing:
        raise ValueError(f"Missing parameters: {missing}")

    resolved_sql, ordered_values = convert_sql_to_pyodbc(sql, params)

    if DRY_RUN:
        return {
            "dry_run": True,
            "message": "Dry run enabled. SQL was validated but not executed.",
            "resolved_sql": resolved_sql,
            "ordered_parameter_values": ordered_values,
            "required_parameters": required_params
        }

    conn = get_db_connection()

    try:
        df = pd.read_sql_query(resolved_sql, conn, params=ordered_values)
    finally:
        conn.close()

    total_row_count = int(len(df))

    if max_rows and max_rows > 0:
        df = df.head(max_rows)

    records = []

    for record in df.to_dict(orient="records"):
        records.append({
            key: make_json_safe(value)
            for key, value in record.items()
        })

    return {
        "dry_run": False,
        "total_row_count": total_row_count,
        "returned_row_count": int(len(df)),
        "columns": list(df.columns),
        "records": records
    }


# -------------------------------------------------
# MCP tools
# -------------------------------------------------

@mcp.tool(
    name="hello_world",
    description="Simple test tool to verify that the Conflict Check MCP server is callable from Claude Desktop."
)
def hello_world() -> str:
    return "Hello from Conflict Check MCP. The server is running successfully."


@mcp.tool(
    name="health_check",
    description="Check whether the Conflict Check MCP server can load the Excel files and whether DB configuration exists."
)
def health_check() -> Dict[str, Any]:
    status = {
        "server": "conflict-check",
        "dry_run": DRY_RUN,
        "base_dir": BASE_DIR,
        "query_matrix_path": QUERY_MATRIX_PATH,
        "schema_file_path": SCHEMA_FILE_PATH,
        "query_matrix_exists": os.path.exists(QUERY_MATRIX_PATH),
        "schema_file_exists": os.path.exists(SCHEMA_FILE_PATH),
        "db_server_configured": bool(os.getenv("DB_SERVER")),
        "db_database_configured": bool(os.getenv("DB_DATABASE"))
    }

    try:
        catalog = build_query_catalog()
        status["query_count"] = len(catalog)
        status["query_matrix_load_status"] = "success"
    except Exception as exc:
        status["query_count"] = 0
        status["query_matrix_load_status"] = "failed"
        status["query_matrix_error"] = str(exc)

    return status


@mcp.tool(
    name="list_available_conflict_queries",
    description="List all available conflict-check SQL queries from the query matrix Excel file."
)
def list_available_conflict_queries() -> Dict[str, Any]:
    catalog = build_query_catalog()

    safe_catalog = []

    for item in catalog:
        safe_catalog.append({
            "query_id": item["query_id"],
            "section": item["section"],
            "objective": item["objective"],
            "parameters_raw": item["parameters_raw"],
            "required_parameters_detected": extract_sql_parameters(item["sql"])
        })

    return {
        "query_matrix_path": QUERY_MATRIX_PATH,
        "query_count": len(safe_catalog),
        "queries": safe_catalog
    }


@mcp.tool(
    name="get_conflict_query_details",
    description="Get one conflict-check query by query_id, including section, objective, SQL text, and detected parameters."
)
def get_conflict_query_details(query_id: str) -> Dict[str, Any]:
    item = get_query_by_id(query_id)

    return {
        "query_id": item["query_id"],
        "section": item["section"],
        "objective": item["objective"],
        "parameters_raw": item["parameters_raw"],
        "required_parameters_detected": extract_sql_parameters(item["sql"]),
        "sql": item["sql"]
    }


@mcp.tool(
    name="run_conflict_check_query",
    description="Run one approved conflict-check SQL query by query_id. In dry-run mode, this validates and returns SQL without executing against DB."
)
def run_conflict_check_query(
    query_id: str,
    parameters_json: str = "{}",
    max_rows: int = 100
) -> Dict[str, Any]:

    item = get_query_by_id(query_id)

    try:
        params = json.loads(parameters_json) if parameters_json else {}
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid parameters_json: {exc}")

    result = execute_query(
        sql=item["sql"],
        params=params,
        max_rows=max_rows
    )

    return {
        "query_id": item["query_id"],
        "section": item["section"],
        "objective": item["objective"],
        "execution_result": result
    }


@mcp.tool(
    name="run_full_conflict_check_report",
    description="Run all conflict-check report queries from the Excel query matrix using the same JSON input parameters."
)
def run_full_conflict_check_report(
    parameters_json: str = "{}",
    max_rows_per_query: int = 50
) -> Dict[str, Any]:

    try:
        params = json.loads(parameters_json) if parameters_json else {}
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid parameters_json: {exc}")

    catalog = build_query_catalog()
    outputs = []

    for item in catalog:
        try:
            result = execute_query(
                sql=item["sql"],
                params=params,
                max_rows=max_rows_per_query
            )

            outputs.append({
                "query_id": item["query_id"],
                "section": item["section"],
                "objective": item["objective"],
                "status": "success",
                "result": result
            })

        except Exception as exc:
            outputs.append({
                "query_id": item["query_id"],
                "section": item["section"],
                "objective": item["objective"],
                "status": "failed",
                "error": str(exc)
            })

    return {
        "total_queries": len(catalog),
        "dry_run": DRY_RUN,
        "outputs": outputs
    }


@mcp.tool(
    name="get_conflict_schema_summary",
    description="Return sheet-level and column-level summary from the schema/linkage workbook."
)
def get_conflict_schema_summary() -> Dict[str, Any]:
    return get_schema_summary()


# -------------------------------------------------
# Main entry point for Claude Desktop MCP
# IMPORTANT:
# Do not print anything here.
# Claude communicates with MCP servers over stdin/stdout.
# -------------------------------------------------

if __name__ == "__main__":
    mcp.run()