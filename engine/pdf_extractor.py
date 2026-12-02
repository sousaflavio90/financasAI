"""Extrai texto e metadados de PDFs protegidos por senha usando PyPDF2.

A senha deve ser informada na variável global PDF_PASSWORD (diretamente no código
ou via variável de ambiente PDF_PASSWORD).
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

# Variável global com a senha dos PDFs.
# Preencha diretamente aqui (ex.: "123456") ou defina a variável de ambiente PDF_PASSWORD.
PDF_PASSWORD = '02175212157'


def list_pdf_files(input_dir: Path) -> list[Path]:
    """Lista arquivos PDF na pasta informada (case-insensitive para .pdf/.PDF)."""
    if not input_dir.exists():
        raise FileNotFoundError(f"Pasta de entrada não encontrada: {input_dir}")

    return sorted(
        (
            path
            for path in input_dir.iterdir()
            if path.is_file() and path.suffix.lower() == ".pdf"
        ),
        key=lambda p: p.name.lower(),
    )


def _serialize_metadata(metadata: Any) -> dict[str, str]:
    """Converte metadados do PyPDF2 para um dicionário JSON-serializável."""
    if not metadata:
        return {}
    return {str(key).lstrip("/"): str(value) for key, value in metadata.items()}


def extract_pdf_data(pdf_path: Path) -> dict[str, Any]:
    """Descriptografa (se necessário) e extrai metadados e texto de um PDF."""
    try:
        from PyPDF2 import PdfReader # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "PyPDF2 não está instalado. Execute: pip install -r requirements.txt"
        ) from exc

    reader = PdfReader(str(pdf_path))

    if reader.is_encrypted:
        if not PDF_PASSWORD:
            raise ValueError(
                f"O arquivo '{pdf_path.name}' está protegido por senha, mas "
                "a variável global PDF_PASSWORD está vazia."
            )
        decrypt_status = reader.decrypt(PDF_PASSWORD)
        if decrypt_status == 0:
            raise ValueError(
                f"Senha incorreta na variável global PDF_PASSWORD para '{pdf_path.name}'."
            )

    pages_text: list[str] = []
    for page in reader.pages:
        pages_text.append(page.extract_text() or "")

    return {
        "arquivo": pdf_path.name,
        "caminho": str(pdf_path),
        "total_paginas": len(reader.pages),
        "criptografado": bool(reader.is_encrypted),
        "metadados": _serialize_metadata(reader.metadata),
        "paginas": [
            {"pagina": idx + 1, "texto": text}
            for idx, text in enumerate(pages_text)
        ],
        "texto_completo": "\n\n".join(pages_text).strip(),
    }


def save_outputs(
    extracted_items: list[dict[str, Any]],
    output_dir: Path,
    output_format: str = "all",
) -> None:
    """Salva o conteúdo extraído em arquivos .txt individuais e/ou JSON consolidado."""
    output_dir.mkdir(parents=True, exist_ok=True)

    if output_format in {"txt", "all"}:
        for item in extracted_items:
            txt_path = output_dir / f"{Path(item['arquivo']).stem}.txt"
            txt_path.write_text(item["texto_completo"], encoding="utf-8")

    if output_format in {"json", "all"}:
        json_path = output_dir / "pdfs_extraidos.json"
        json_path.write_text(
            json.dumps(extracted_items, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


def extract_all_pdfs(
    input_dir: Path,
    output_dir: Path,
    output_format: str = "all",
) -> list[dict[str, Any]]:
    """Processa todos os PDFs de input_dir e salva os dados extraídos em output_dir."""
    pdf_files = list_pdf_files(input_dir)
    if not pdf_files:
        print(f"Nenhum arquivo PDF encontrado em '{input_dir}'.")
        return []

    print(f"Encontrados {len(pdf_files)} PDF(s) em '{input_dir}'. Extraindo...")

    extracted_items: list[dict[str, Any]] = []
    errors: list[tuple[str, str]] = []

    for pdf_path in pdf_files:
        try:
            data = extract_pdf_data(pdf_path)
            extracted_items.append(data)
            print(f"  [OK] {pdf_path.name} ({data['total_paginas']} página(s))")
        except Exception as exc:
            errors.append((pdf_path.name, str(exc)))
            print(f"  [ERRO] {pdf_path.name}: {exc}")

    if extracted_items:
        save_outputs(extracted_items, output_dir, output_format=output_format)
        print(f"Concluído: {len(extracted_items)} PDF(s) extraído(s) em '{output_dir}'.")

    if errors:
        print(f"Falhas em {len(errors)} arquivo(s).")

    return extracted_items


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Extrai texto e metadados de PDFs protegidos por senha usando PyPDF2."
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=Path("downloads"),
        help="Pasta com os arquivos PDF (padrão: ./downloads).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("extracted"),
        help="Pasta de saída para os textos/JSON extraídos (padrão: ./extracted).",
    )
    parser.add_argument(
        "--format",
        choices=["all", "json", "txt"],
        default="txt",
        help="Formato de saída: txt, json ou all (padrão: txt).",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    extract_all_pdfs(
        input_dir=args.input,
        output_dir=args.output,
        output_format=args.format,
    )


if __name__ == "__main__":
    main()
