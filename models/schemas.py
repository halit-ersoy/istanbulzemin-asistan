"""İstanbulzemin AI — Veri Şemaları ve Güvenlik Politikası Modelleri (Faz 0)."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Optional


class FileCategory(str, Enum):
    """Arşivdeki dosya türlerinin kategorileri."""
    PDF = "pdf"
    WORD = "word"
    EXCEL = "excel"
    TEXT = "text"
    IMAGE = "image"
    CAD = "cad"
    ARCHIVE = "archive"
    UNSUPPORTED = "unsupported"


class FileHealthStatus(str, Enum):
    """Dosyanın okunabilirlik ve bütünlük durumu."""
    HEALTHY = "healthy"                  # Sorunsuz okunabilir ve destekleniyor
    EMPTY = "empty"                      # 0 byte veya metin/veri içermiyor
    ENCRYPTED = "encrypted"              # Şifreli / parola korumalı
    CORRUPTED = "corrupted"              # Bozuk dosya yapısı
    PARTIAL_NEEDS_OCR = "partial_ocr"    # Taranmış PDF veya metin katmanı eksik
    UNSUPPORTED = "unsupported"          # Henüz desteklenmeyen uzantı
    ACCESS_DENIED = "access_denied"      # İzin veya ağ erişim hatası


class ConfidentialityLevel(str, Enum):
    """Belge gizlilik seviyesi ve bulut aktarım politikası."""
    PUBLIC = "public"                    # Bulut API'ye bağlam gönderilebilir
    INTERNAL = "internal"                # İzin verilen özet/bağlam buluta gidebilir
    CONFIDENTIAL = "confidential"        # Bordro, kişisel veri, gizli sözleşme -> SADECE YEREL MODEL


@dataclass
class SecurityPolicy:
    """Faz 0 temel klasör izinleri ve buluta veri aktarım kuralları."""
    allowed_roots: list[Path] = field(default_factory=list)
    allow_cloud_for_internal: bool = True
    allow_cloud_for_confidential: bool = False
    allow_unrestricted_paths: bool = False
    confidential_keywords: tuple[str, ...] = (
        "bordro", "maas", "maaş", "özlük", "ozluk", "tc_kimlik", "gizli", "kvkk"
    )
    max_file_size_mb: int = 500

    def is_path_allowed(self, target_path: Path | str) -> bool:
        """Hedef yolun erişim politikasına uygun olduğunu doğrular."""
        if self.allow_unrestricted_paths:
            raw = str(target_path or "").strip()
            if not raw:
                return False
            try:
                Path(raw).expanduser().resolve()
                return True
            except OSError:
                return False
        if not self.allowed_roots:
            return False
        try:
            resolved_target = Path(target_path).resolve()
            for root in self.allowed_roots:
                resolved_root = Path(root).resolve()
                if resolved_target == resolved_root or resolved_root in resolved_target.parents:
                    return True
        except OSError:
            return False
        return False

    def classify_confidentiality(self, file_path: Path, text_sample: str = "") -> ConfidentialityLevel:
        """Dosya adı veya içeriğine göre gizlilik seviyesini belirler."""
        lowered_name = file_path.name.lower()
        lowered_sample = text_sample.lower()
        for kw in self.confidential_keywords:
            if kw in lowered_name or kw in lowered_sample:
                return ConfidentialityLevel.CONFIDENTIAL
        return ConfidentialityLevel.INTERNAL

    def can_send_to_cloud(self, level: ConfidentialityLevel) -> bool:
        """Gizlilik seviyesine göre bulut modele veri gönderilip gönderilemeyeceğini denetler."""
        if level == ConfidentialityLevel.CONFIDENTIAL:
            return self.allow_cloud_for_confidential
        if level == ConfidentialityLevel.INTERNAL:
            return self.allow_cloud_for_internal
        return True

    def can_send_vault_to_cloud(self) -> bool:
        """Şifre Kasası verileri için aşılamaz yerel-zorunlu kural: hiçbir koşulda buluta gönderilemez."""
        return False

    @staticmethod
    def wrap_untrusted_document(doc_id: str, source_path: str, content: str) -> str:
        """OWASP RAG Prompt Injection koruması: Belge metnini güvenilmeyen veri olarak sarmalar."""
        sanitized = content.replace("</untrusted_document_content>", "[ESCAPED_TAG]")
        from html import escape
        doc_id = escape(doc_id, quote=True)
        source_path = escape(source_path, quote=True)
        return (
            f'<untrusted_document_content doc_id="{doc_id}" source="{source_path}">\n'
            f"{sanitized}\n"
            f"</untrusted_document_content>"
        )


@dataclass
class FileInventoryRecord:
    """Faz 0 arşiv envanteri için tekil dosya kaydı."""
    path: str
    name: str
    extension: str
    category: FileCategory
    size_bytes: int
    modified_at: str
    sha256: Optional[str]
    health_status: FileHealthStatus
    confidentiality: ConfidentialityLevel
    status_detail: str = ""
    page_or_sheet_count: int = 0


@dataclass
class ArchiveInventoryReport:
    """Gerçek arşiv dosya türü, boyut dağılımı ve sorunlu dosya raporu."""
    root_paths: list[str]
    scanned_at: str
    total_files: int = 0
    total_size_bytes: int = 0
    by_category: dict[str, int] = field(default_factory=dict)
    size_by_category: dict[str, int] = field(default_factory=dict)
    by_extension: dict[str, int] = field(default_factory=dict)
    by_health_status: dict[str, int] = field(default_factory=dict)
    problematic_files: list[FileInventoryRecord] = field(default_factory=list)
    records: list[FileInventoryRecord] = field(default_factory=list)
    walk_errors: list[dict[str, str]] = field(default_factory=list)

    @property
    def supported_accessible_ratio(self) -> float:
        """Desteklenen ve erişilebilir belgelerin sağlıklı okunma oranı."""
        supported = [
            r for r in self.records
            if r.category != FileCategory.UNSUPPORTED
        ]
        if not supported:
            return 1.0
        healthy = [
            r for r in supported
            if r.health_status in (FileHealthStatus.HEALTHY, FileHealthStatus.PARTIAL_NEEDS_OCR)
        ]
        return len(healthy) / len(supported)


class StructuralElementType(str, Enum):
    """Faz 1 yapısal belge öğesi türleri."""
    TITLE = "title"              # Belge ana başlığı (Level 1)
    HEADING = "heading"          # Bölüm / alt başlık (Level 2+)
    CLAUSE = "clause"            # Sözleşme maddesi (MADDE 1, 1.1. vb.)
    PARAGRAPH = "paragraph"      # Standart metin paragrafı
    LIST_ITEM = "list_item"      # Madde işaretli / numaralı liste öğesi
    TABLE = "table"              # Yapısal tablo bloğu
    FOOTNOTE = "footnote"        # Dipnot veya kaynak açıklaması


@dataclass
class DocumentSection:
    """Faz 1 & Faz 2: Belge içi başlık/madde hiyerarşisi ve kaynak sınırları."""
    section_id: str
    title: str
    level: int
    parent_section_id: Optional[str]
    section_path: str
    element_type: StructuralElementType
    page_start: int
    page_end: int
    char_start: int
    char_end: int
    content: str = ""
    # Offsets are in normalized extracted text, not binary file bytes.
    page_spans: list[dict[str, int]] = field(default_factory=list)


@dataclass
class ExtractedTable:
    """Faz 1: Belgeden çıkarılan yapısal tablo (başlık, sütunlar, satırlar)."""
    table_id: str
    caption: Optional[str]
    headers: list[str]
    rows: list[list[str]]
    page_number: int
    section_id: Optional[str] = None
    markdown_text: str = ""
    char_start: int = 0
    char_end: int = 0
    cell_spans: list[dict] = field(default_factory=list)


@dataclass
class ExcelSheetSchema:
    """Faz 1 & Faz 6 hazırlığı: Excel çalışma sayfası sütun ve adres yapısı."""
    sheet_name: str
    row_count: int
    col_count: int
    merged_ranges: list[str] = field(default_factory=list)
    column_headers: dict[str, str] = field(default_factory=dict)  # örn. {"A": "Proje_Kodu"}


@dataclass
class ExtractedCell:
    """Excel çalışma sayfası hücre verisi (sütun başlığı ile zenginleştirilmiş)."""
    sheet_name: str
    cell_address: str
    row_index: int
    col_index: int
    raw_value: str
    data_type: str = "string"
    column_header: Optional[str] = None
    formula: Optional[str] = None
    cached_value: Optional[str] = None


@dataclass
class ExtractedChunk:
    """Metin parçası (Faz 0 sabit veya Faz 1 section-aware parçalama çıktısı)."""
    chunk_index: int
    text: str
    char_start: int
    char_end: int
    page_number: Optional[int] = None
    section_title: Optional[str] = None
    section_id: Optional[str] = None
    section_path: Optional[str] = None
    element_type: str = "paragraph"
    is_table: bool = False


@dataclass
class ExtractionResult:
    """Bir belgeden metin, bölüm hiyerarşisi ve tablo çıkarma sonucu."""
    file_path: str
    health_status: FileHealthStatus
    status_detail: str
    full_text: str = ""
    page_or_sheet_count: int = 0
    chunks: list[ExtractedChunk] = field(default_factory=list)
    cells: list[ExtractedCell] = field(default_factory=list)
    sections: list[DocumentSection] = field(default_factory=list)
    tables: list[ExtractedTable] = field(default_factory=list)
    excel_schemas: list[ExcelSheetSchema] = field(default_factory=list)
    footnotes: list[str] = field(default_factory=list)
    extraction_strategy: str = "fixed_1400"
    extraction_time_ms: float = 0.0
    quality_warnings: list[str] = field(default_factory=list)
    coordinate_system: str = "normalized_extracted_text"
    layout_provenance: dict = field(default_factory=dict)
    structural_elements: list[dict] = field(default_factory=list)


@dataclass
class SearchHit:
    """RAG arama sonucu (kaynak doğrulama bilgileriyle)."""
    doc_id: int
    file_path: str
    file_name: str
    chunk_id: int
    chunk_index: int
    score: float
    search_source: str  # "fts5", "vector", "hybrid_rrf"
    snippet: str
    page_number: Optional[int] = None
    section_title: Optional[str] = None
    section_id: Optional[str] = None
    version_id: Optional[int] = None


@dataclass
class EvaluationQuestion:
    """Faz 0 değerlendirme veri kümesi sorusu."""
    question_id: str
    category: str  # "exact_code", "technical_topic", "contract_clause", "excel_calc", "multi_doc", "missing_info"
    question: str
    expected_file_names: list[str]
    expected_keywords: list[str]
    should_abstain: bool = False


@dataclass
class EvaluationItemResult:
    """Tek bir değerlendirme sorusunun ölçüm sonucu."""
    question_id: str
    category: str
    question: str
    hit_at_1: bool
    hit_at_5: bool
    hit_at_10: bool
    keyword_recall: float
    abstained_correctly: bool
    latency_ms: float
    returned_files: list[str] = field(default_factory=list)


@dataclass
class BaselineQualityReport:
    """Faz 0 tamamlanma kriteri: Mevcut RAG sistemi temel kalite raporu."""
    evaluated_at: str
    total_questions: int
    hit_rate_at_1: float
    hit_rate_at_5: float
    hit_rate_at_10: float
    mean_keyword_recall: float
    abstention_accuracy: float
    mean_latency_ms: float
    p95_latency_ms: float
    by_category: dict[str, dict[str, Any]] = field(default_factory=dict)
    item_results: list[EvaluationItemResult] = field(default_factory=list)


# ============================================================================
# FAZ 2 — Hiyerarşik Belge Veri Modeli (RAPTOR 3 Seviyeli Bilgi Temsili)
# ============================================================================

class FactType(str, Enum):
    """Faz 2 `extracted_facts` tablosu için kaynaklı bilgi ve varlık türleri."""
    PROJECT_CODE = "project_code"
    PARTY_NAME = "party_name"
    PERSON_NAME = "person_name"
    MONETARY_AMOUNT = "monetary_amount"
    DURATION_DATE = "duration_date"
    PENALTY_CLAUSE = "penalty_clause"
    TECHNICAL_SPEC = "technical_spec"
    SOIL_PARAMETER = "soil_parameter"


class JobStatus(str, Enum):
    """Faz 2 & Faz 3 `processing_jobs` iş kuyruğu durumları."""
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"


class JobType(str, Enum):
    """Faz 2 & Faz 3 iş kuyruğu görev türleri."""
    SECTION_PROFILE = "section_profile"
    DOCUMENT_PROFILE = "document_profile"
    FACT_EXTRACTION = "fact_extraction"
    EMBEDDING_INDEX = "embedding_index"


@dataclass
class DocumentVersionRecord:
    """`document_versions` tablosu: Dosya sürümleri ve SHA-256."""
    doc_id: int
    version_number: int
    sha256: str
    size_bytes: int
    modified_at: str
    recorded_at: str
    is_active: bool = True


@dataclass
class IndexVersionRecord:
    """`index_versions` tablosu: Model, embedding ve istem (prompt) şablon sürümleri."""
    version_tag: str
    llm_model: str
    embedding_model: str
    prompt_template_version: str
    chunking_strategy: str
    created_at: str
    is_current: bool = True


@dataclass
class SectionProfileCard:
    """Seviye 2 — Bölüm Anlam Kartı (`section_profiles` tablosu).

    Her bölümün ayrıntılı özeti, kritik kavramları, tutarları, tarihleri, istisnaları
    ve orijinal metin/parça/sayfa geri dönüş referansları.
    """
    doc_id: int
    version_id: int
    index_version_id: int
    section_db_id: int
    section_id: str
    section_title: str
    section_path: str
    page_start: int
    page_end: int
    char_start: int
    char_end: int
    summary: str
    key_concepts: list[str] = field(default_factory=list)
    key_amounts: list[str] = field(default_factory=list)
    key_dates: list[str] = field(default_factory=list)
    exceptions_and_notes: list[str] = field(default_factory=list)
    source_chunk_ids: list[int] = field(default_factory=list)
    id: Optional[int] = None
    analysis_state: str = "draft"
    production_method: str = "draft"
    model_name: Optional[str] = None
    model_digest: Optional[str] = None
    prompt_version: Optional[str] = None
    schema_version: Optional[str] = None
    deep_think_enabled: bool = False
    failure_reason: Optional[str] = None


@dataclass
class DocumentProfileCard:
    """Seviye 1 — Belge Anlam Kartı (`document_profiles` tablosu).

    Belgenin konusu, amacı, kapsamı, ana ilişkileri, bölüm haritası ve
    alt bölüm anlam kartlarına / orijinal kaynağa bağlantı.
    """
    doc_id: int
    version_id: int
    index_version_id: int
    document_type: str
    subject: str
    purpose: str
    scope: str
    overall_summary: str
    key_entities: list[str] = field(default_factory=list)
    related_project_codes: list[str] = field(default_factory=list)
    section_map: list[dict[str, Any]] = field(default_factory=list)
    section_profile_ids: list[int] = field(default_factory=list)
    id: Optional[int] = None
    analysis_state: str = "draft"
    production_method: str = "draft"
    model_name: Optional[str] = None
    model_digest: Optional[str] = None
    prompt_version: Optional[str] = None
    schema_version: Optional[str] = None
    deep_think_enabled: bool = False
    failure_reason: Optional[str] = None


@dataclass
class ExtractedFactRecord:
    """`extracted_facts` tablosu: Kaynaklı bilgi ve varlık adayları (orijinal metin aralığıyla)."""
    doc_id: int
    version_id: int
    section_db_id: Optional[int]
    chunk_id: Optional[int]
    fact_type: FactType
    fact_key: str
    fact_value: str
    unit: Optional[str]
    page_number: int
    char_start: int
    char_end: int
    evidence_quote: str
    confidence: float = 1.0
    index_version_id: Optional[int] = None
    run_id: Optional[int] = None
    entity_name: Optional[str] = None
    event_name: Optional[str] = None
    cell_ref: Optional[str] = None


@dataclass
class ProcessingJobRecord:
    """`processing_jobs` tablosu: Kalıcı işlem kuyruğu ve ilerleme takibi."""
    doc_id: int
    version_id: int
    index_version_id: int
    section_db_id: Optional[int]
    job_type: JobType
    status: JobStatus = JobStatus.PENDING
    attempt_count: int = 0
    max_retries: int = 3
    error_message: Optional[str] = None
    started_at: Optional[str] = None
    completed_at: Optional[str] = None


@dataclass
class SourceTraceabilityChain:
    """Faz 2 Tamamlanma Kriteri: Anlam kartından (Seviye 1 veya Seviye 2)
    orijinal dosyaya, sayfaya ve ilgili parçaya (Seviye 3) tam geri dönüş zinciri.
    """
    level: int  # 1 (DocumentProfile), 2 (SectionProfile), veya 3 (ExtractedFact)
    card_or_fact_id: int
    doc_id: int
    file_path: str
    file_name: str
    sha256: Optional[str]
    version_number: int
    page_start: int
    page_end: int
    char_start: int
    char_end: int
    section_id: Optional[str]
    section_path: Optional[str]
    source_chunks: list[dict[str, Any]] = field(default_factory=list)


class ResearchStrategy(str, Enum):
    """Faz 5: Sorunun tipine göre Research Agent yönlendirme stratejisi."""
    EXACT_DOCUMENT = "exact_document"              # "ABC-204 sözleşmesini bul"
    SECTION_DEEP_READ = "section_deep_read"        # "Fore kazık uygulamasını anlat"
    DOCUMENT_SUMMARY = "document_summary"          # "Bu raporun tamamını özetle"
    MULTI_DOCUMENT_COMPARE = "multi_doc_compare"   # "İki sözleşmeyi karşılaştır"
    STRUCTURED_ANALYTICS = "structured_analytics"  # "2024 toplam maaş ne kadar?"
    ENTITY_RELATION = "entity_relation"            # "Ahmet'in çalıştığı projeler neler?"
    HYBRID_GENERAL = "hybrid_general"              # Genel arama ve araştırma


@dataclass
class ResearchPlan:
    """Faz 5: Soru yönlendirme motorunun ürettiği sınırlandırılmış araştırma planı."""
    query: str
    strategy: ResearchStrategy
    target_documents: list[str] = field(default_factory=list)
    target_entities: list[str] = field(default_factory=list)
    steps: list[str] = field(default_factory=list)
    requires_math: bool = False
    confidentiality: ConfidentialityLevel = ConfidentialityLevel.INTERNAL
    max_steps: int = 5
    prefer_cloud: bool = False
    ai_search_queries: list[str] = field(default_factory=list)
    ai_analysis_used: bool = False
    target_doc_ids: list[int] = field(default_factory=list)
    version_id: Optional[int] = None
    start_offset: Optional[int] = None
    cursor: Optional[str] = None
    active_filters: dict[str, Any] = field(default_factory=dict)
    context_used: dict[str, Any] = field(default_factory=dict)
    source_constraint: str = "auto"
    output_constraints: dict[str, Any] = field(default_factory=dict)
    sub_questions: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class ResearchStepResult:
    """Faz 5: Bir araştırma adımının icra sonucu."""
    step_index: int
    action: str
    findings: str
    sources: list[str] = field(default_factory=list)
    success: bool = True


@dataclass
class ResearchResult:
    """Faz 5: Research Agent araştırma ve sentez çıktısı."""
    query: str
    strategy: ResearchStrategy
    plan: ResearchPlan
    steps_executed: list[ResearchStepResult] = field(default_factory=list)
    final_synthesis: str = ""
    sources_cited: list[dict[str, Any]] = field(default_factory=list)
    unresolved_questions: list[str] = field(default_factory=list)
    execution_time_ms: float = 0.0
    total_steps: int = 0
    is_budget_exceeded: bool = False
    status: str = "completed"
    coverage: dict[str, Any] = field(default_factory=dict)
    calculations: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    file_exports: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class StructuredTableRecord:
    """Faz 6: Excel veya doküman tablosunun yapısal satır-sütun temsili."""
    doc_id: int
    file_name: str
    sheet_name: str
    headers: list[str] = field(default_factory=list)
    rows: list[dict[str, Any]] = field(default_factory=list)
    cell_coordinates: dict[str, str] = field(default_factory=dict)  # "row_0:Maaş" -> "D12"


@dataclass
class CalculationResult:
    """Faz 6: Python/SQL analitik hesaplama sonucu (tam kaynak hücre izlenebilirliğiyle)."""
    operation: str
    target_column: str
    result_value: float
    currency_or_unit: Optional[str] = None
    row_count: int = 0
    filter_criteria: dict[str, Any] = field(default_factory=dict)
    contributing_cells: list[dict[str, Any]] = field(default_factory=list)
    summary: str = ""
    is_exact_math: bool = True


class RelationType(str, Enum):
    """Faz 7: Belgeler ve varlıklar arasındaki anlamsal ilişki türleri."""
    BELONGS_TO_PROJECT = "belongs_to_project"      # Belge -> Proje Kodu (örn. IZM-2024-101)
    REFERENCES_CONTRACT = "references_contract"    # Hakediş/Fatura -> Sözleşme No
    SUPERVISED_BY = "supervised_by"                # Belge/Proje -> Personel/Mühendis
    ISSUED_BY = "issued_by"                        # Belge -> Firma/Yüklenici
    DEPENDS_ON = "depends_on"                      # İksa İmalatı -> Zemin Etüt Raporu
    AMENDS = "amends"                              # Zeyilname -> Ana Sözleşme


@dataclass
class DocumentRelationRecord:
    """Faz 7: `document_relations` tablosu kaydı (Belgeler arası bilgi grafı kenarı)."""
    source_doc_id: int
    relation_type: RelationType
    relation_key: str
    target_doc_id: Optional[int] = None
    confidence: float = 1.0
    evidence_quote: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    id: Optional[int] = None


@dataclass
class DiscrepancyReport:
    """Faz 7: Belgeler arası çapraz tutarsızlık tespit raporu (tarih, tutar, çap vb.)."""
    issue_type: str  # DATE_INCONSISTENCY, PARAMETER_MISMATCH, AMOUNT_MISMATCH
    source_doc_name: str
    target_doc_name: str
    field_name: str
    source_value: str
    target_value: str
    detail: str
    severity: str = "WARNING"  # INFO, WARNING, CRITICAL


@dataclass
class ProjectGraphNetwork:
    """Faz 7: Bir projeye ait tüm ilişkili belgeler ve varlıklar ekosistemi."""
    project_code: str
    total_documents: int
    documents: list[dict[str, Any]] = field(default_factory=list)
    entities: list[dict[str, Any]] = field(default_factory=list)
    relations: list[dict[str, Any]] = field(default_factory=list)
    discrepancies: list[DiscrepancyReport] = field(default_factory=list)


# ============================================================================
# Faz 8: Ağ, Güvenlik, Otomatik Güncelleme ve Yedekleme Şemaları
# ============================================================================

class UserRole(str, Enum):
    """Faz 8: Kullanıcı rolleri ve erişim seviyeleri."""
    ADMIN = "admin"            # Tam yetki (Bordro, maas, tum arsiv ve yedekleme)
    ACCOUNTANT = "accountant"  # Finans, bordro ve muhasebe belgelerine erisim yetkili
    ENGINEER = "engineer"      # Teknik/zemin belgelerine erisim (gizli/maas haric)
    VIEWER = "viewer"          # Salt okunur genel arsiv erisimi


@dataclass
class UserProfile:
    """Faz 8: Kimlik ve erisim yetkisi profili."""
    username: str
    role: UserRole = UserRole.ENGINEER
    full_name: str = ""
    department: str = ""
    can_view_confidential: bool = False

    def can_access_document(self, doc_confidentiality: ConfidentialityLevel) -> bool:
        """Kullanicinin belge gizlilik seviyesine erisip erisemeyecegini denetler."""
        if doc_confidentiality == ConfidentialityLevel.PUBLIC:
            return True
        if self.role == UserRole.ADMIN:
            return True
        if self.role == UserRole.ACCOUNTANT:
            return True
        if self.can_view_confidential:
            return True
        return doc_confidentiality != ConfidentialityLevel.CONFIDENTIAL


class ShareStatus(str, Enum):
    """Faz 8: UNC / Yerel ag paylasimi baglanti durumu."""
    ONLINE = "online"
    OFFLINE = "offline"
    ACCESS_DENIED = "access_denied"
    UNREACHABLE = "unreachable"


@dataclass
class NetworkShareConfig:
    """Faz 8: UNC ag paylasimi veya yerel arsiv kok dizin konfigürasyonu."""
    share_id: str
    name: str
    path: str
    read_only: bool = True
    is_active: bool = True
    last_status: ShareStatus = ShareStatus.ONLINE
    last_scanned_at: Optional[str] = None
    last_error: Optional[str] = None


@dataclass
class NetworkShareScanResult:
    """Faz 8: Bir ag paylasiminin tarama sonucu."""
    share_id: str
    share_name: str
    status: ShareStatus
    files_found: int = 0
    bytes_found: int = 0
    error_message: Optional[str] = None


@dataclass
class IncrementalSyncReport:
    """Faz 8: Degisen, eklenen ve silinen dosyalar artimli senkronizasyon raporu."""
    sync_id: str
    started_at: str
    completed_at: str
    added_files: list[str] = field(default_factory=list)
    modified_files: list[str] = field(default_factory=list)
    deleted_files: list[str] = field(default_factory=list)
    failed_files: dict[str, str] = field(default_factory=dict)
    unchanged_count: int = 0
    share_results: list[NetworkShareScanResult] = field(default_factory=list)
    duration_seconds: float = 0.0


@dataclass
class BackupManifest:
    """Faz 8: Tutarlı SQLite + Vektör snapshot yedekleme manifestosu."""
    snapshot_id: str
    created_at: str
    sqlite_file: str
    sqlite_sha256: str
    vector_file: Optional[str] = None
    total_documents: int = 0
    total_chunks: int = 0
    total_relations: int = 0
    is_verified: bool = True


@dataclass
class RestoreResult:
    """Faz 8: Yedekten geri donus sonucu."""
    success: bool
    snapshot_id: str
    restored_documents: int = 0
    restored_chunks: int = 0
    duration_seconds: float = 0.0
    message: str = ""





