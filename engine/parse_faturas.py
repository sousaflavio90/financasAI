"""Faz o parse dos textos extraídos em extracted/ para identificar registros de compras
das faturas do cartão Santander e exporta tudo para JSON.
"""

from __future__ import annotations

import argparse
from datetime import date
import json
from pathlib import Path
import re
from typing import Any
from datetime import datetime as dt, timedelta

SECTION_NAMES = (
    "Pagamento e Demais Créditos",
    "Parcelamentos",
    "Despesas",
)

# Linha de cabeçalho de cartão: ex. "FLAVIO S DA VITORIA -  5155 XXXX XXXX 3114"
CARD_HEADER_RE = re.compile(
    r"^(@?\s*[A-ZÀ-Ú][A-ZÀ-Ú\s]+?)\s*-\s*(\d{4}\s+XXXX\s+XXXX\s+(\d{4}))\s*$"
)

# Data de vencimento no cabeçalho da fatura
VENCIMENTO_RE = re.compile(r"Vencimento\s*\n\s*(\d{2}/\d{2}/\d{4})")

# Separa blocos colados no mesmo texto (ex.: "100,00Despesas", "83,09VALOR TOTAL", "0,00@ FLAVIO...")
GLUED_SECTION_RE = re.compile(
    r"(-?\d[\d.]*,\d{2})\s*(Pagamento e Demais Créditos|Parcelamentos|Despesas|VALOR TOTAL\b)"
)
GLUED_TOTAL_CARD_RE = re.compile(
    r"^(VALOR TOTAL\s+-?\d[\d.]*,\d{2}\s+-?\d[\d.]*,\d{2})(@?\s*[A-ZÀ-Ú].+)$"
)
# Separa duas transações coladas na mesma linha (ex.: "... 22,003 27/09 ..." ou "... 58,30 20/08 ...")
SPLIT_INLINE_TX_RE = re.compile(
    r"(?<=\d,\d{2})\s*(?=(?:[123]\s+)?\d{2}/\d{2}\s+[A-Z0-9*])"
)

# Registro de transação:
# [codigo 1|2|3 opcional] DD/MM <descricao> [PP/TT opcional] <valor_brl> [valor_usd opcional]
TX_RE = re.compile(
    r"^(?:(?P<codigo>[123])\s+)?"
    r"(?P<data>\d{2}/\d{2})\s+"
    r"(?P<descricao>.+?)\s+"
    r"(?:(?P<parcela>\d{2}/\d{2})\s+)?"
    r"(?P<valor_brl>-?\d{1,3}(?:\.\d{3})*,\d{2})"
    r"(?:\s+(?P<valor_usd>-?\d{1,3}(?:\.\d{3})*,\d{2}))?$"
)

COTACAO_RE = re.compile(r"^COTA[ÇC][ÃA]O DOLAR R\$\s*(\d[\d.]*,\d+)$")
IOF_RE = re.compile(r"^IOF DESPESA NO EXTERIOR\s+(\d[\d.]*,\d{2})$")
VALOR_TOTAL_RE = re.compile(
    r"^VALOR TOTAL\s+(-?\d[\d.]*,\d{2})\s+(-?\d[\d.]*,\d{2})$"
)


def parse_brl_number(value: str) -> float:
    """Converte número no formato brasileiro (1.234,56) para float."""
    return float(value.replace(".", "").replace(",", "."))


def infer_iso_date(compra: dict[str, Any]) -> str | None:

    dd, mm = compra.get("data",'').split("/")[0], compra.get("data",'').split("/")[1]
    venc_fatura = dt.strptime(compra.get("vencimento_fatura", '01/01/1900'), '%d/%m/%Y')

    if compra.get('tipo') != 'parcelamento':
        dummy_date = venc_fatura - timedelta(days=15)
    else:
        dummy_date = venc_fatura - timedelta(days=compra.get('parcela_atual',1)*30)

    yy = dummy_date.year
    return f"{yy}-{mm}-{dd}"


def _normalize_lines(text: str) -> list[str]:
    """Descola seções e múltiplas transações concatenadas na mesma linha."""
    expanded: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        line = GLUED_SECTION_RE.sub(r"\1\n\2", line)
        for sub_line in line.splitlines():
            sub_line = GLUED_TOTAL_CARD_RE.sub(r"\1\n\2", sub_line.strip())
            for atomic_line in sub_line.splitlines():
                for part in SPLIT_INLINE_TX_RE.split(atomic_line.strip()):
                    cleaned = part.strip()
                    if cleaned:
                        expanded.append(cleaned)
    return expanded


def _classify_record_type(secao: str, descricao: str, valor_brl: float) -> str:
    """Classifica o lançamento entre compra, parcelamento, estorno, tarifa ou pagamento."""
    if secao == "Pagamento e Demais Créditos":
        return "pagamento_credito"
    if valor_brl < 0:
        return "estorno"
    if valor_brl == 0 or "ANUIDADE" in descricao.upper():
        return "tarifa_anuidade"
    if secao == "Parcelamentos":
        return "parcelamento"
    return "compra"


def parse_invoice_text(
    text: str,
    source_name: str,
    include_credits: bool = False,
) -> dict[str, Any]:
    """Extrai registros de compras e resumo de validação de uma fatura em texto."""
    venc_match = VENCIMENTO_RE.search(text)
    vencimento = venc_match.group(1) if venc_match else None

    lines = _normalize_lines(text)

    in_details = False
    current_card_holder: str | None = None
    current_card_masked: str | None = None
    current_card_last4: str | None = None
    current_section: str | None = None

    records: list[dict[str, Any]] = []
    card_totals_checked: list[dict[str, Any]] = []
    current_card_sum_brl = 0.0
    last_record: dict[str, Any] | None = None

    for line in lines:
        if line == "Detalhamento da Fatura":
            in_details = True
            continue

        if not in_details:
            continue

        if line.startswith("Resumo da Fatura"):
            break

        # Ignora marcadores de página e cabeçalhos de tabela
        if re.match(r"^\d+/\d+$", line) or line == "Compra Data Descrição Parcela R$ US$":
            continue

        card_match = CARD_HEADER_RE.match(line)
        if card_match:
            current_card_holder = " ".join(card_match.group(1).lstrip("@ ").split())
            current_card_masked = " ".join(card_match.group(2).split())
            current_card_last4 = card_match.group(3)
            current_section = None
            current_card_sum_brl = 0.0
            last_record = None
            continue

        if line in SECTION_NAMES:
            current_section = line
            last_record = None
            continue

        total_match = VALOR_TOTAL_RE.match(line)
        if total_match:
            reported_brl = parse_brl_number(total_match.group(1))
            card_totals_checked.append(
                {
                    "cartao_final": current_card_last4,
                    "valor_total_fatura_brl": reported_brl,
                    "soma_extraida_brl": round(current_card_sum_brl, 2),
                    "diferenca_brl": round(reported_brl - current_card_sum_brl, 2),
                }
            )
            current_card_sum_brl = 0.0
            last_record = None
            continue

        if current_section is None:
            continue

        cotacao_match = COTACAO_RE.match(line)
        if cotacao_match and last_record is not None:
            last_record["cotacao_dolar"] = parse_brl_number(cotacao_match.group(1))
            continue

        iof_match = IOF_RE.match(line)
        if iof_match:
            iof_val = parse_brl_number(iof_match.group(1))
            current_card_sum_brl += iof_val
            if last_record is not None:
                last_record["iof_exterior_brl"] = iof_val
            continue

        tx_match = TX_RE.match(line)
        if not tx_match:
            continue

        valor_brl = parse_brl_number(tx_match.group("valor_brl"))
        valor_usd_str = tx_match.group("valor_usd")
        valor_usd = parse_brl_number(valor_usd_str) if valor_usd_str else None
        parcela = tx_match.group("parcela")

        # "VALOR TOTAL" do cartão soma apenas débitos positivos de Parcelamentos + Despesas
        if current_section in ("Despesas", "Parcelamentos") and valor_brl > 0:
            current_card_sum_brl += valor_brl

        if current_section == "Pagamento e Demais Créditos" and not include_credits:
            last_record = None
            continue

        parcela_atual = int(parcela.split("/")[0]) if parcela else None
        total_parcelas = int(parcela.split("/")[1]) if parcela else None
        descricao = " ".join(tx_match.group("descricao").split())

        record: dict[str, Any] = {
            "arquivo": source_name,
            "vencimento_fatura": vencimento,
            "cartao_titular": current_card_holder,
            "cartao_numero": current_card_masked,
            "cartao_final": current_card_last4,
            "secao": current_section,
            "tipo": _classify_record_type(current_section, descricao, valor_brl),
            "codigo_compra": tx_match.group("codigo"),
            "data": tx_match.group("data"),
            "descricao": descricao,
            "parcela": parcela,
            "parcela_atual": parcela_atual,
            "total_parcelas": total_parcelas,
            "valor_brl": valor_brl,
            "valor_usd": valor_usd,
        }
        record["data_iso"] = infer_iso_date(record)
        records.append(record)
        last_record = record

    return {
        "arquivo": source_name,
        "vencimento_fatura": vencimento,
        "total_registros": len(records),
        "validacao_cartoes": card_totals_checked,
        "registros": records,
    }


def parse_directory(
    input_dir: Path,
    output_path: Path,
    include_credits: bool = False,
) -> dict[str, Any]:
    """Lê todos os .txt em input_dir, extrai as compras e grava o JSON final."""
    if not input_dir.exists():
        raise FileNotFoundError(f"Pasta de entrada não encontrada: {input_dir}")

    txt_files = sorted(
        (p for p in input_dir.iterdir() if p.is_file() and p.suffix.lower() == ".txt"),
        key=lambda p: p.name.lower(),
    )

    if not txt_files:
        raise FileNotFoundError(f"Nenhum arquivo .txt encontrado em: {input_dir}")

    all_records: list[dict[str, Any]] = []
    invoices_summary: list[dict[str, Any]] = []

    for txt_path in txt_files:
        text = txt_path.read_text(encoding="utf-8")
        parsed = parse_invoice_text(
            text=text,
            source_name=txt_path.name,
            include_credits=include_credits,
        )
        all_records.extend(parsed["registros"])
        invoices_summary.append(
            {
                "arquivo": parsed["arquivo"],
                "vencimento_fatura": parsed["vencimento_fatura"],
                "total_registros": parsed["total_registros"],
                "validacao_cartoes": parsed["validacao_cartoes"],
            }
        )

    output_data = {
        "total_faturas": len(txt_files),
        "total_registros": len(all_records),
        "faturas": invoices_summary,
        "compras": all_records,
    }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(output_data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return output_data


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Extrai registros de compras dos textos em extracted/ para JSON."
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=Path("extracted"),
        help="Pasta com os arquivos .txt extraídos (padrão: ./extracted).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("compras_extraidas.json"),
        help="Arquivo JSON de saída (padrão: ./compras_extraidas.json).",
    )
    parser.add_argument(
        "--incluir-creditos",
        action="store_true",
        help="Inclui também lançamentos da seção 'Pagamento e Demais Créditos'.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    result = parse_directory(
        input_dir=args.input,
        output_path=args.output,
        include_credits=args.incluir_creditos,
    )
    print(
        f"Faturas processadas: {result['total_faturas']} | "
        f"Registros extraídos: {result['total_registros']} | "
        f"JSON salvo em: {args.output}"
    )


if __name__ == "__main__":
    main()
