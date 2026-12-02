"""Pipeline ETL de faturas: download do Gmail -> extração de PDFs -> parse para JSON."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from engine.gmail_downloader import CREDENTIALS_JSON, TOKEN_JSON, run_download
from engine.parse_faturas import parse_directory
from engine.pdf_extractor import extract_all_pdfs

DOWNLOADS_DIR = Path("downloads")
EXTRACTED_DIR = Path("extracted")
OUTPUT_JSON = Path("compras_extraidas.json")

DEFAULT_GMAIL_QUERY = "from:faturaporemail@santander.com.br after:2025/01/01"
DEFAULT_EXTENSIONS = ["pdf"]


def clean_workspace() -> None:
    """Remove arquivos gerados de execuções anteriores."""
    for folder in (DOWNLOADS_DIR, EXTRACTED_DIR):
        if not folder.exists():
            continue
        for item in folder.iterdir():
            if item.is_dir():
                shutil.rmtree(item)
            else:
                item.unlink()

    OUTPUT_JSON.unlink(missing_ok=True)


def run_etl() -> dict[str, Any]:
    """Executa o fluxo completo: gmail_downloader > pdf_extractor > parse_faturas."""

    clean_workspace()
    
    print("=== [1/3] Baixando faturas do Gmail ===")
    run_download(
        credentials_path=CREDENTIALS_JSON,
        token_path=TOKEN_JSON,
        output_dir=DOWNLOADS_DIR,
        raw_query=DEFAULT_GMAIL_QUERY,
        extensions=DEFAULT_EXTENSIONS,
    )

    print("\n=== [2/3] Extraindo texto dos PDFs ===")
    extract_all_pdfs(
        input_dir=DOWNLOADS_DIR,
        output_dir=EXTRACTED_DIR,
        output_format="txt",
    )

    print("\n=== [3/3] Fazendo parse das compras para JSON ===")
    result = parse_directory(
        input_dir=EXTRACTED_DIR,
        output_path=OUTPUT_JSON,
        include_credits=False,
    )
    print(
        f"Concluído: {result['total_faturas']} fatura(s), "
        f"{result['total_registros']} registro(s) salvos em '{OUTPUT_JSON}'."
    )
    return result


def main() -> None:
    run_etl()


if __name__ == "__main__":
    main()
