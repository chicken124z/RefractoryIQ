from __future__ import annotations

import os
import re
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING, Any

from .config import KNOWN_SKUS
from .schemas import KnowledgeDocDetail, KnowledgeDocSummary, RetrievedChunk

if TYPE_CHECKING:
    from langchain_chroma import Chroma
    from langchain_huggingface import HuggingFaceEmbeddings
    from langchain_openai import OpenAIEmbeddings

__all__ = ["KnowledgeBaseService", "extract_skus_from_text", "normalize_text"]

_HEADING = re.compile(r"^ {0,3}(#{1,2})[ \t]+([^\r\n]*)(?:\r?\n|$)", re.MULTILINE)
_TRADE_TERMS = re.compile(
    r"(?<![a-z0-9])(?:fob|cif|ddp|incoterms|moq|coa|sgs|ispm(?:-?15)?|packing|quote|lead[ -]?time|"
    r"invoice|certificate|inspection|origin|documents?|batch|fumigation|customs|hs\s*code|payment)"
    r"(?![a-z0-9])|报价|装柜|托盘|海运|清关|发票|装箱单|证书|检验|原产地|批次|熏蒸|单证|付款",
    re.IGNORECASE,
)
_TRADE_TOPIC_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("incoterms", re.compile(r"(?<![a-z0-9])(?:fob|cif|ddp|incoterms)(?![a-z0-9])|贸易术语|装运港|目的港|海运", re.I)),
    ("customs_docs", re.compile(r"(?<![a-z0-9])(?:invoice|packing\s*list|customs|hs\s*code|ispm(?:-?15)?|fumigation|origin|documents?)(?![a-z0-9])|商业发票|装箱单|海关|清关|熏蒸|木质包装|原产地|单证", re.I)),
    ("coa_inspection", re.compile(r"(?<![a-z0-9])(?:coa|certificate|sgs|inspection|batch)(?![a-z0-9])|批次|炉批|检验|第三方|证书", re.I)),
    ("commercial_review", re.compile(r"(?<![a-z0-9])(?:quote|quotation|pricing|unit\s*price|lead[ -]?time|payment|validity|moq)(?![a-z0-9])|报价|单价|交期|付款|审批", re.I)),
)
_SPEC_TERMS = re.compile(
    r"(?<![a-z0-9])(?:temp(?:erature)?|thermal[ -]?shock|specs?|specifications?|compare|comparison|"
    r"versus|al2o3|sio2|zro2|cao|ccs|dimensions?|sizes?|density|conductivity|install(?:ation)?|"
    r"curing|dry[- ]?out|lining)(?![a-z0-9])|温度|热震|规格|对比|比较|成分|导热|施工|养护|烘炉",
    re.IGNORECASE,
)
_PACKING_TERMS = re.compile(
    r"(?<![a-z0-9])(?:pack(?:ing|aging)?|pallets?|moq|lead[ -]?time|delivery|fob|cif|ddp|"
    r"ship(?:ping)?|export|container|quote|quotation|pricing|rfq)(?![a-z0-9])|"
    r"包装|托盘|交期|交货期|起订|装柜|海运|报价|询价",
    re.IGNORECASE,
)
_CONSULT_TERMS = re.compile(
    r"(?<![a-z0-9])(?:compare|comparison|recommend|operating details|service conditions|application)"
    r"(?![a-z0-9])|工况|选型|对比|比较|推荐",
    re.IGNORECASE,
)
_TRADE_DOC_IDS = ("trade_compliance_sop", "00_product_catalog")
_METADATA_FIELDS = ("chunk_id", "doc_id", "sku", "title", "section", "source_file")
_CHUNK_SIZE = 900
_CHUNK_OVERLAP = 120


def normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def extract_skus_from_text(text: str, known_skus: tuple[str, ...] = KNOWN_SKUS) -> list[str]:
    alternatives = "|".join(re.escape(sku) for sku in sorted(filter(None, known_skus), key=len, reverse=True))
    if not alternatives:
        return []
    pattern = re.compile(rf"(?<![a-z0-9])(?:{alternatives})(?![a-z0-9])", re.IGNORECASE | re.ASCII)
    return list(dict.fromkeys(match[0].upper() for match in pattern.finditer(text)))


def _section_windows(content: str):
    if not content.strip():
        return

    start = 0
    while len(content) - start > _CHUNK_SIZE:
        end = start + _CHUNK_SIZE
        for whitespace in re.finditer(r"\s+", content[end - _CHUNK_OVERLAP:end]):
            end_at_whitespace = start + _CHUNK_SIZE - _CHUNK_OVERLAP + whitespace.end()
            end = end_at_whitespace
        yield content[start:end]

        start = end - _CHUNK_OVERLAP
        whitespace = re.search(r"\s+", content[start:start + 40])
        if whitespace:
            start += whitespace.end()
    yield content[start:]


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)*|[\u3400-\u9fff]", text.casefold()))


def _trade_terms(text: str) -> set[str]:
    return set(_TRADE_TERMS.findall(normalize_text(text).casefold()))


def _trade_topics(text: str) -> set[str]:
    normalized = normalize_text(text)
    return {topic for topic, pattern in _TRADE_TOPIC_PATTERNS if pattern.search(normalized)}


class KnowledgeBaseService:
    def __init__(
        self,
        knowledge_dir: Path,
        chroma_dir: Path,
        embedding_model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
        collection_name: str = "refractory_kb",
        embedding_provider: str = "local",
        embedding_api_key: str = "",
        embedding_base_url: str = "",
    ) -> None:
        self.knowledge_dir = knowledge_dir
        self.chroma_dir = chroma_dir
        self.embedding_model = embedding_model
        self.collection_name = collection_name
        self.embedding_provider = (embedding_provider or "local").strip().lower()
        self.embedding_api_key = embedding_api_key
        self.embedding_base_url = embedding_base_url
        self._embeddings: HuggingFaceEmbeddings | OpenAIEmbeddings | None = None
        self._vectorstore: Chroma | None = None
        self._index_lock = RLock()

    def _get_embeddings(self) -> HuggingFaceEmbeddings | OpenAIEmbeddings:
        if self._embeddings is None:
            if self.embedding_provider == "openai":
                from langchain_openai import OpenAIEmbeddings

                kwargs: dict[str, Any] = {
                    "model": self.embedding_model,
                    "api_key": self.embedding_api_key,
                    "check_embedding_ctx_length": False,
                }
                if self.embedding_base_url:
                    kwargs["base_url"] = self.embedding_base_url
                self._embeddings = OpenAIEmbeddings(**kwargs)
                return self._embeddings

            from langchain_huggingface import HuggingFaceEmbeddings

            cache_name = f"models--{self.embedding_model.replace('/', '--')}"
            cache_dir = Path.home() / ".cache" / "huggingface" / "hub" / cache_name
            model_kwargs: dict[str, Any] = {"device": "cpu"}
            if cache_dir.exists():
                os.environ.setdefault("HF_HUB_OFFLINE", "1")
                os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
                model_kwargs["local_files_only"] = True
            self._embeddings = HuggingFaceEmbeddings(
                model_name=self.embedding_model,
                model_kwargs=model_kwargs,
                encode_kwargs={"normalize_embeddings": True},
            )
        return self._embeddings

    def _get_vectorstore(self) -> Chroma:
        if self._vectorstore is None:
            from langchain_chroma import Chroma

            self.chroma_dir.mkdir(parents=True, exist_ok=True)
            self._vectorstore = Chroma(
                collection_name=self.collection_name,
                embedding_function=self._get_embeddings(),
                persist_directory=str(self.chroma_dir),
            )
        return self._vectorstore

    def _read_document(self, path: Path) -> KnowledgeDocDetail:
        with path.open(encoding="utf-8", newline="") as source:
            content = source.read()

        doc_id = path.stem
        sku = doc_id if doc_id in KNOWN_SKUS else "GENERAL"
        headings = list(_HEADING.finditer(content))
        title = next((match[2].strip() for match in headings if match[1] == "#"), doc_id)
        sections = []
        section = "Overview"
        start = 0
        for heading in headings:
            sections.append((section, content[start:heading.start()]))
            section = heading[2].strip() if heading[1] == "##" else "Overview"
            start = heading.end()
        sections.append((section, content[start:]))

        chunks: list[RetrievedChunk] = []
        for section, body in sections:
            for window in _section_windows(body):
                chunks.append(RetrievedChunk(
                    chunk_id=f"{doc_id}#c{len(chunks) + 1:02d}",
                    doc_id=doc_id,
                    sku=sku,
                    title=title,
                    section=section,
                    source_file=path.name,
                    content=window,
                ))
        return KnowledgeDocDetail(
            doc_id=doc_id,
            sku=sku,
            title=title,
            source_file=path.name,
            chunk_count=len(chunks),
            updated_at=datetime.fromtimestamp(path.stat().st_mtime, tz=UTC).isoformat(),
            content=content,
            chunks=chunks,
        )

    def _read_documents(self) -> list[KnowledgeDocDetail]:
        return [self._read_document(path) for path in sorted(self.knowledge_dir.glob("*.md"))]

    def rebuild_index(self) -> dict[str, Any]:
        with self._index_lock:
            vs = self._get_vectorstore()
            docs = self._read_documents()
            all_chunks = [chunk for doc in docs for chunk in doc.chunks]
            existing = vs.get()
            ids = existing.get("ids") or []
            if ids:
                vs.delete(ids=ids)
            if all_chunks:
                vs.add_texts(
                    texts=[chunk.content for chunk in all_chunks],
                    metadatas=[chunk.model_dump(include=set(_METADATA_FIELDS)) for chunk in all_chunks],
                    ids=[chunk.chunk_id for chunk in all_chunks],
                )
            return {
                "doc_count": len(docs),
                "chunk_count": len(all_chunks),
                "skus": sorted({chunk.sku for chunk in all_chunks if chunk.sku != "GENERAL"}),
            }

    def ensure_index(self) -> dict[str, Any]:
        with self._index_lock:
            vs = self._get_vectorstore()
            chunk_count = vs._collection.count()
            if chunk_count == 0:
                return self.rebuild_index()
            metadata = vs.get(include=["metadatas"]).get("metadatas") or []
            return {
                "doc_count": len({item["doc_id"] for item in metadata}),
                "chunk_count": chunk_count,
                "skus": sorted({item["sku"] for item in metadata if item["sku"] != "GENERAL"}),
            }

    def retrieve(
        self, query: str, target_skus: list[str] | None = None, top_k: int = 6
    ) -> list[RetrievedChunk]:
        with self._index_lock:
            self.ensure_index()
            return self._retrieve(query, target_skus, top_k)

    def _retrieve(self, query: str, target_skus: list[str] | None, top_k: int) -> list[RetrievedChunk]:
        vs = self._get_vectorstore()
        requested_skus = list(dict.fromkeys([
            *(sku.strip().upper() for sku in target_skus or [] if sku.strip()),
            *extract_skus_from_text(query),
        ]))
        query_tokens = _tokens(query)
        candidates: dict[str, RetrievedChunk] = {}
        selected: dict[str, RetrievedChunk] = {}

        def add_vector_matches(matches) -> None:
            for document, distance in matches:
                metadata = {field: document.metadata[field] for field in _METADATA_FIELDS}
                score = round(1.0 / (1.0 + max(float(distance), 0.0)), 4)
                if metadata["sku"] in requested_skus:
                    score = round(score + 0.15, 4)
                chunk = RetrievedChunk(**metadata, content=document.page_content, score=score)
                existing = candidates.get(chunk.chunk_id)
                if existing is None or chunk.score > existing.score:
                    candidates[chunk.chunk_id] = chunk

        def keyword_score(chunk: RetrievedChunk) -> float:
            overlap = query_tokens & _tokens(f"{chunk.title} {chunk.section} {chunk.content}")
            return round(0.14 * len(overlap) / max(len(query_tokens), 1), 4)

        wants_specs = bool(_SPEC_TERMS.search(query))
        wants_packing = bool(_PACKING_TERMS.search(query))
        if requested_skus and len(requested_skus) <= 3 and wants_specs and wants_packing:
            per_sku = 4
        elif requested_skus and len(requested_skus) <= 3 and (wants_specs or wants_packing):
            per_sku = 3
        else:
            per_sku = 2

        add_vector_matches(vs.similarity_search_with_score(query, k=max(top_k * 2, 12)))
        for sku in requested_skus:
            add_vector_matches(vs.similarity_search_with_score(query, k=max(per_sku, 4), filter={"sku": sku}))
            if (doc := self.get_document(sku)) is not None:
                for chunk in doc.chunks:
                    if chunk.chunk_id not in candidates and chunk.sku == sku:
                        candidates[chunk.chunk_id] = chunk.model_copy(
                            update={"score": round(keyword_score(chunk) + 0.15, 4)},
                        )
            matches = [chunk for chunk in candidates.values() if chunk.doc_id == sku and chunk.sku == sku]
            adjusted: list[RetrievedChunk] = []
            for chunk in matches:
                delta = 0.0
                sec = chunk.section or ""
                is_packing = any(tok in sec for tok in ("包装", "订货与出口", "包装与储存"))
                if wants_specs and ("标准技术规格" in sec or chunk.chunk_id.endswith("#c01")):
                    delta += 0.08
                if is_packing:
                    delta += 0.08 if wants_packing else -0.08
                adjusted.append(
                    chunk.model_copy(update={"score": round(chunk.score + delta, 4)})
                    if delta else chunk
                )
            for chunk in adjusted:
                candidates[chunk.chunk_id] = chunk
            adjusted.sort(key=lambda chunk: chunk.score, reverse=True)
            selected.update((chunk.chunk_id, chunk) for chunk in adjusted[:per_sku])

        query_trade_terms = _trade_terms(query)
        query_topics = _trade_topics(query)
        if query_trade_terms or query_topics:
            trade_chunks = {chunk.chunk_id: chunk for chunk in candidates.values() if chunk.doc_id in _TRADE_DOC_IDS}
            for doc_id in _TRADE_DOC_IDS:
                if (doc := self.get_document(doc_id)) is not None:
                    for chunk in doc.chunks:
                        if chunk.chunk_id not in trade_chunks:
                            trade_chunks[chunk.chunk_id] = chunk.model_copy(update={"score": keyword_score(chunk)})
            if trade_chunks:
                scored_trade: list[tuple[tuple[int, int, float, float], set[str], RetrievedChunk]] = []
                for chunk in trade_chunks.values():
                    chunk_text = f"{chunk.section} {chunk.content}"
                    matched_topics = query_topics & _trade_topics(chunk_text)
                    term_overlap = len(query_trade_terms & _trade_terms(chunk_text))
                    rank_key = (
                        len(matched_topics),
                        term_overlap,
                        keyword_score(chunk),
                        chunk.score,
                    )
                    scored_trade.append((rank_key, matched_topics, chunk))
                scored_trade.sort(key=lambda item: item[0], reverse=True)

                chosen_trade: list[RetrievedChunk] = []
                covered_topics: set[str] = set()
                # Pick topic-matched compliance chunks covering distinct query subtopics first (up to 3)
                for rank_key, matched_topics, chunk in scored_trade:
                    if len(chosen_trade) >= 3:
                        break
                    if matched_topics and not (matched_topics <= covered_topics):
                        chosen_trade.append(chunk)
                        covered_topics.update(matched_topics)
                for rank_key, matched_topics, chunk in scored_trade:
                    if len(chosen_trade) >= 3:
                        break
                    if chunk not in chosen_trade and (rank_key[0] > 0 or rank_key[1] > 0):
                        chosen_trade.append(chunk)
                if not chosen_trade:
                    chosen_trade.append(scored_trade[0][2])

                for chunk in chosen_trade:
                    boosted_score = max(chunk.score, round(keyword_score(chunk) + 0.05, 4))
                    boosted_chunk = chunk.model_copy(update={"score": boosted_score}) if boosted_score != chunk.score else chunk
                    candidates[boosted_chunk.chunk_id] = boosted_chunk
                    selected[boosted_chunk.chunk_id] = boosted_chunk
        elif len(requested_skus) >= 2 or _CONSULT_TERMS.search(query):
            if (catalog := self.get_document("00_product_catalog")) is not None:
                consult_chunk = next(
                    (c for c in catalog.chunks if "选材" in (c.section or "")),
                    None,
                )
                if consult_chunk is not None:
                    boosted = consult_chunk.model_copy(
                        update={"score": round(max(consult_chunk.score, keyword_score(consult_chunk)) + 0.12, 4)},
                    )
                    candidates[boosted.chunk_id] = boosted
                    selected[boosted.chunk_id] = boosted

        limit = max(top_k, len(selected), len(requested_skus) * per_sku + 3)
        remaining = sorted(
            (
                chunk for chunk in candidates.values()
                if chunk.chunk_id not in selected
                and (not requested_skus or chunk.sku in requested_skus or chunk.sku == "GENERAL")
            ),
            key=lambda chunk: chunk.score,
            reverse=True,
        )
        results = [*selected.values(), *remaining[:max(0, limit - len(selected))]]
        return sorted(results, key=lambda chunk: chunk.score, reverse=True)

    def list_documents(self) -> list[KnowledgeDocSummary]:
        return [
            KnowledgeDocSummary(**doc.model_dump(exclude={"content", "chunks"}))
            for doc in self._read_documents()
        ]

    def get_document(self, doc_id: str) -> KnowledgeDocDetail | None:
        for path in sorted(self.knowledge_dir.glob("*.md")):
            if path.stem == doc_id:
                return self._read_document(path)
        return None

    def get_all_chunks(self) -> dict[str, RetrievedChunk]:
        return {chunk.chunk_id: chunk for doc in self._read_documents() for chunk in doc.chunks}
