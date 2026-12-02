"""Script para baixar anexos de e-mails do Gmail filtrados por assunto ou palavras-chave.

Usa a Gmail API com autenticação OAuth2 (credentials.json do Google Cloud).
"""

from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Any

# Escopo somente leitura: suficiente para buscar e-mails e baixar anexos.
SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]

INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

CREDENTIALS_JSON = Path(".credentials.json")
TOKEN_JSON = Path(".token.json")


def build_query(
    subject: str | None = None,
    keywords: str | None = None,
    raw_query: str | None = None,
) -> str:
    """Monta a string de busca na sintaxe oficial do Gmail."""
    parts = ["has:attachment"]

    if subject:
        cleaned = subject.strip()
        if cleaned:
            parts.append(f"subject:({cleaned})")

    if keywords:
        cleaned = keywords.strip()
        if cleaned:
            parts.append(cleaned)

    if raw_query:
        cleaned = raw_query.strip()
        if cleaned:
            parts.append(cleaned)

    return " ".join(parts)


def sanitize_filename(filename: str) -> str:
    """Remove diretórios e caracteres inválidos do nome do arquivo."""
    base_name = Path(filename).name.strip()
    sanitized = INVALID_FILENAME_CHARS.sub("_", base_name)
    return sanitized or "anexo_sem_nome"


def normalize_extensions(extensions: list[str] | None) -> set[str] | None:
    """Normaliza lista de extensões (ex.: ['pdf', '.XML'] -> {'.pdf', '.xml'})."""
    if not extensions:
        return None
    normalized: set[str] = set()
    for item in extensions:
        for ext in item.split(","):
            cleaned = ext.strip().lower()
            if not cleaned:
                continue
            if not cleaned.startswith("."):
                cleaned = f".{cleaned}"
            normalized.add(cleaned)
    return normalized or None


def decode_base64url(data: str) -> bytes:
    """Decodifica payload base64url retornado pela Gmail API."""
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def format_internal_date(internal_date_ms: str | int | None) -> str:
    """Converte internalDate (milissegundos UTC) em YYYY-MM-DD."""
    if not internal_date_ms:
        return "sem-data"
    try:
        timestamp_s = int(internal_date_ms) / 1000.0
        dt = datetime.fromtimestamp(timestamp_s, tz=timezone.utc)
        return dt.strftime("%Y-%m-%d")
    except (TypeError, ValueError, OSError):
        return "sem-data"


def get_header(payload: dict[str, Any], name: str, default: str = "") -> str:
    """Extrai o valor de um cabeçalho MIME pelo nome (case-insensitive)."""
    target = name.lower()
    for header in payload.get("headers", []):
        if header.get("name", "").lower() == target:
            return str(header.get("value", default))
    return default


def iter_attachment_parts(payload: dict[str, Any] | None):
    """Percorre recursivamente partes MIME e gera partes com arquivo anexo."""
    if not payload:
        return

    filename = payload.get("filename")
    body = payload.get("body", {})
    if filename and (body.get("attachmentId") or body.get("data")):
        yield payload

    for part in payload.get("parts", []):
        yield from iter_attachment_parts(part)


def unique_destination(
    output_dir: Path,
    date_prefix: str,
    message_id: str,
    filename: str,
) -> Path:
    """Gera caminho único para evitar sobrescrever anexos com o mesmo nome."""
    safe_name = sanitize_filename(filename)
    stem = Path(safe_name).stem
    suffix = Path(safe_name).suffix
    short_id = message_id[:8]

    candidate = output_dir / f"{date_prefix}_{short_id}_{safe_name}"
    counter = 1
    while candidate.exists():
        candidate = output_dir / f"{date_prefix}_{short_id}_{stem}_{counter}{suffix}"
        counter += 1
    return candidate


def get_gmail_service(credentials_path: Path, token_path: Path):
    """Autentica via OAuth2 e retorna o client da Gmail API."""
    try:
        from google.auth.exceptions import RefreshError # type: ignore
        from google.auth.transport.requests import Request # type: ignore
        from google.oauth2.credentials import Credentials # type: ignore
        from google_auth_oauthlib.flow import InstalledAppFlow # type: ignore
        from googleapiclient.discovery import build # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "Dependências não instaladas. Execute: pip install -r requirements.txt"
        ) from exc

    creds = None
    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
            except RefreshError:
                creds = None

        if not creds or not creds.valid:
            if not credentials_path.exists():
                raise FileNotFoundError(
                    f"Arquivo de credenciais não encontrado em: {credentials_path}\n"
                    "Baixe o JSON do cliente OAuth (Desktop app) no Google Cloud Console "
                    "e salve com esse nome."
                )
            flow = InstalledAppFlow.from_client_secrets_file(
                str(credentials_path), SCOPES
            )
            creds = flow.run_local_server(port=0)

        token_path.parent.mkdir(parents=True, exist_ok=True)
        token_path.write_text(creds.to_json(), encoding="utf-8")

    return build("gmail", "v1", credentials=creds)


def list_matching_message_ids(
    service: Any,
    query: str,
    limit: int | None = None,
) -> list[str]:
    """Lista IDs de mensagens que correspondem ao filtro, com paginação."""
    message_ids: list[str] = []
    page_token: str | None = None

    while True:
        remaining = (limit - len(message_ids)) if limit else 500
        if limit and remaining <= 0:
            break

        batch_size = min(500, remaining)
        response = (
            service.users()
            .messages()
            .list(userId="me", q=query, maxResults=batch_size, pageToken=page_token)
            .execute()
        )

        messages = response.get("messages", [])
        message_ids.extend(msg["id"] for msg in messages)

        page_token = response.get("nextPageToken")
        if not page_token or (limit and len(message_ids) >= limit):
            break

    return message_ids[:limit] if limit else message_ids


def download_attachments_for_message(
    service: Any,
    message_id: str,
    output_dir: Path,
    allowed_extensions: set[str] | None = None,
) -> list[Path]:
    """Baixa todos os anexos de uma mensagem específica."""
    message = (
        service.users()
        .messages()
        .get(userId="me", id=message_id, format="full")
        .execute()
    )

    payload = message.get("payload", {})
    subject = get_header(payload, "Subject", "(sem assunto)")
    date_prefix = format_internal_date(message.get("internalDate"))

    saved_files: list[Path] = []
    for part in iter_attachment_parts(payload):
        raw_filename = part.get("filename", "")
        safe_name = sanitize_filename(raw_filename)

        if allowed_extensions and Path(safe_name).suffix.lower() not in allowed_extensions:
            continue

        body = part.get("body", {})
        if "data" in body:
            raw_bytes = decode_base64url(body["data"])
        elif "attachmentId" in body:
            attachment = (
                service.users()
                .messages()
                .attachments()
                .get(userId="me", messageId=message_id, id=body["attachmentId"])
                .execute()
            )
            raw_bytes = decode_base64url(attachment["data"])
        else:
            continue

        dest = unique_destination(output_dir, date_prefix, message_id, safe_name)
        dest.write_bytes(raw_bytes)
        saved_files.append(dest)
        print(f"  [OK] {dest.name} (Assunto: {subject})")

    return saved_files


def run_download(
    credentials_path: Path,
    token_path: Path,
    output_dir: Path,
    subject: str | None = None,
    keywords: str | None = None,
    raw_query: str | None = None,
    extensions: list[str] | None = None,
    limit: int | None = None,
) -> list[Path]:
    """Executa autenticação, busca filtrada e download dos anexos."""
    query = build_query(subject=subject, keywords=keywords, raw_query=raw_query)
    allowed_exts = normalize_extensions(extensions)

    print(f"Buscando e-mails com filtro: {query}")
    service = get_gmail_service(credentials_path, token_path)
    message_ids = list_matching_message_ids(service, query=query, limit=limit)

    if not message_ids:
        print("Nenhum e-mail encontrado para esse filtro.")
        return []

    print(f"Encontrados {len(message_ids)} e-mail(s). Baixando anexos em '{output_dir}'...")
    output_dir.mkdir(parents=True, exist_ok=True)

    all_saved: list[Path] = []
    for msg_id in message_ids:
        all_saved.extend(
            download_attachments_for_message(
                service=service,
                message_id=msg_id,
                output_dir=output_dir,
                allowed_extensions=allowed_exts,
            )
        )

    print(f"Concluído: {len(all_saved)} anexo(s) salvo(s).")
    return all_saved


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Baixa anexos de e-mails do Gmail filtrados por assunto ou palavras-chave."
    )
    parser.add_argument(
        "--subject",
        help='Filtro no assunto (ex.: "fatura" ou "fatura OR boleto").',
    )
    parser.add_argument(
        "--keywords",
        help='Palavras-chave no e-mail (ex.: "nota fiscal").',
    )
    parser.add_argument(
        "--query",
        help='Filtro extra na sintaxe do Gmail (ex.: "from:banco@exemplo.com after:2026/01/01").',
        default="from:faturaporemail@santander.com.br after:2025/01/01"
    )
    parser.add_argument(
        "--ext",
        action="append",
        help="Filtrar extensões de anexo (ex.: --ext pdf --ext xml ou --ext pdf,xml).",
        default=['pdf']
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Máximo de e-mails a processar (padrão: todos os encontrados).",
    )
    parser.add_argument(
        "--credentials",
        type=Path,
        default=CREDENTIALS_JSON,
        help="Caminho do arquivo credentials.json (padrão: ./credentials.json).",
    )
    parser.add_argument(
        "--token",
        type=Path,
        default=TOKEN_JSON,
        help="Caminho do token OAuth em cache (padrão: ./token.json).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("downloads"),
        help="Pasta de destino dos anexos (padrão: ./downloads).",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    run_download(
        credentials_path=args.credentials,
        token_path=args.token,
        output_dir=args.output,
        subject=args.subject,
        keywords=args.keywords,
        raw_query=args.query,
        extensions=args.ext,
        limit=args.limit,
    )


if __name__ == "__main__":
    main()
