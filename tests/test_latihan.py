from datetime import date, timedelta
import json
from pathlib import Path
import pytest

from app import config
from app.agent.graph import _dispatch_tool
from app.agent.guardrails import evaluate_booking_guardrail as cek
from app.db.seed import seed_db
from app.observability.tracer import ExecutionTracer
from app.services import library_service

RAKA = {"nim": "2301001", "name": "Raka", "fine_amount": 0}


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch) -> Path:
    db_file = tmp_path / "test_latihan.db"
    pdf_dir = tmp_path / "pdfs"
    pdf_dir.mkdir()

    settings = config.get_settings()
    monkeypatch.setattr(settings, "database_path", str(db_file))
    monkeypatch.setattr(settings, "pdf_output_dir", str(pdf_dir))
    seed_db(db_file)
    return db_file


# --- Latihan 3.3: Guardrail baru (booking maksimal 7 hari ke depan) ---

def test_booking_terlalu_jauh_butuh_persetujuan():
    jauh = (date.today() + timedelta(days=10)).isoformat()
    need, reason = cek(RAKA, 9, 11, jauh)
    assert need is True
    assert "hari ke depan" in reason


def test_booking_besok_lolos():
    besok = (date.today() + timedelta(days=1)).isoformat()
    need, _ = cek(RAKA, 9, 11, besok)
    assert need is False


def test_booking_tepat_7_hari_lolos():
    hari_7 = (date.today() + timedelta(days=7)).isoformat()
    need, _ = cek(RAKA, 9, 11, hari_7)
    assert need is False


# --- Latihan 2.1: Tool list_my_loans ---

def test_list_my_loans_dispatch(temp_db: Path):
    tracer = ExecutionTracer("THR-TEST-LOANS")
    state = {"thread_id": "THR-TEST-LOANS", "nim": "2301002"}
    result, approval, pdf_url = _dispatch_tool(
        "list_my_loans",
        json.dumps({"nim": "2301002"}),
        state,
        tracer,
    )
    assert approval is None
    assert pdf_url is None
    assert len(result["loans"]) == 1
    loan = result["loans"][0]
    assert loan["loan_id"] == "LN-SEED01"
    assert loan["book_id"] == "BK-003"
    assert loan["status"] == "ACTIVE"
    assert date.fromisoformat(loan["due_date"]) < date.today()


# --- Latihan 2.3: Tool get_room_detail ---

def test_get_room_detail_dispatch(temp_db: Path):
    tracer = ExecutionTracer("THR-TEST-ROOM")
    state = {"thread_id": "THR-TEST-ROOM", "nim": "2301001"}
    result, _, _ = _dispatch_tool(
        "get_room_detail",
        json.dumps({"room_id": "RM-C"}),
        state,
        tracer,
    )
    assert result["room_id"] == "RM-C"
    assert result["name"] == "Ruang Kolaborasi C"
    assert result["floor"] == "Lantai 3"
    assert result["capacity"] == 12
    assert "Smartboard" in result["facilities"]


def test_get_room_detail_not_found(temp_db: Path):
    tracer = ExecutionTracer("THR-TEST-ROOM-NF")
    state = {"thread_id": "THR-TEST-ROOM-NF", "nim": "2301001"}
    result, _, _ = _dispatch_tool(
        "get_room_detail",
        json.dumps({"room_id": "RM-Z"}),
        state,
        tracer,
    )
    assert "error" in result


# --- Latihan 3.2: Single source of truth max_room_duration_hours ---

def test_book_room_uses_config_max_hours(temp_db: Path, monkeypatch):
    settings = config.get_settings()
    besok = (date.today() + timedelta(days=1)).isoformat()

    # Saat konfigurasi 2 jam, booking 3 jam wajib ditolak oleh service
    monkeypatch.setattr(settings, "max_room_duration_hours", 2.0)
    with pytest.raises(library_service.BusinessRuleError):
        library_service.book_room("2301001", "RM-A", besok, 9, 12, 4, "Rapat proyek", db_path=temp_db)

    # Saat konfigurasi diubah ke 3 jam, guardrail DAN service harus sama-sama meloloskan
    monkeypatch.setattr(settings, "max_room_duration_hours", 3.0)
    need_hitl, _ = cek(RAKA, 9, 12, besok)
    assert need_hitl is False
    booking = library_service.book_room("2301001", "RM-A", besok, 9, 12, 4, "Rapat proyek", db_path=temp_db)
    assert booking["status"] == "CONFIRMED"
    assert booking["pdf_filename"].endswith(".pdf")


# --- Latihan 3.1: HITL Approve & Reject ---

def test_hitl_approve_and_reject(temp_db: Path):
    besok = (date.today() + timedelta(days=1)).isoformat()
    ap_room = library_service.create_pending_approval(
        thread_id="THR-HITL-1",
        action_type="book_room",
        nim="2301001",
        summary="Booking RM-C 3 jam",
        reason="Durasi booking (3 jam) melebihi batas otomatis 2 jam.",
        payload={
            "nim": "2301001",
            "room_id": "RM-C",
            "booking_date": besok,
            "start_hour": 9,
            "end_hour": 12,
            "attendees": 10,
            "purpose": "Rapat himpunan",
        },
        db_path=temp_db,
    )
    # Sebelum disetujui belum ada di jadwal RM-C
    assert not any(b["room_id"] == "RM-C" for b in library_service.list_bookings(db_path=temp_db))

    approved = library_service.resolve_pending_approval(ap_room["approval_id"], True, "Disetujui", db_path=temp_db)
    assert approved["status"] == "APPROVED"
    assert approved["execution_result"]["status"] == "CONFIRMED"
    assert approved["execution_result"]["pdf_filename"].endswith(".pdf")

    # Pinjaman Nadia -> Tolak
    ap_loan = library_service.create_pending_approval(
        thread_id="THR-HITL-2",
        action_type="borrow_book",
        nim="2301002",
        summary="Pinjam BK-001 (Nadia)",
        reason="Anggota memiliki tunggakan denda Rp12,000.",
        payload={"nim": "2301002", "book_id": "BK-001"},
        db_path=temp_db,
    )
    rejected = library_service.resolve_pending_approval(ap_loan["approval_id"], False, "Lunasi denda dulu", db_path=temp_db)
    assert rejected["status"] == "REJECTED"
    assert rejected["execution_result"] is None
    assert len(library_service.list_loans("2301002", db_path=temp_db)) == 1  # hanya LN-SEED01


# --- Latihan 3.4A: Fault injection + retry + pesan jujur ---

def test_fault_injection_retries_and_returns_honest_error(temp_db: Path):
    library_service.set_fault("catalog_api", True, db_path=temp_db)
    tracer = ExecutionTracer("THR-FAULT")
    state = {"thread_id": "THR-FAULT", "nim": "2301001"}
    result, _, _ = _dispatch_tool(
        "search_books",
        json.dumps({"query": "Clean Code"}),
        state,
        tracer,
    )
    assert result["error"] == "SERVICE_UNAVAILABLE"
    assert "503" in result["message"]
    assert tracer.retries_count == 1
    assert any("Retry search_books" in s["title"] for s in tracer.steps)
