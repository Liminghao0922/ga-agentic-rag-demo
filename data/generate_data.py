"""Generate the sample dataset for the GA-only Agentic RAG demo.

Writes one JSON file per document into ``data/docs``. Each file becomes one blob
and one search document, so ``publisher`` stays a real, filterable metadata
field — which is what makes exclusion queries deterministic.

Usage:
    py data/generate_data.py
"""

from __future__ import annotations

import json
from pathlib import Path

OUTPUT_DIR = Path(__file__).resolve().parent / "docs"

ARTICLES: list[dict[str, str]] = [
    {
        "title": "Contoso、生成AIプラットフォームの国内提供を開始",
        "publisher": "Contoso",
        "category": "generative-ai",
        "language": "ja",
        "published_date": "2026-07-14T09:00:00Z",
        "content": (
            "Contosoは、企業向け生成AIプラットフォームの国内提供を開始したと発表しました。"
            "社内文書を対象とした検索と要約に対応し、既存のIDプロバイダーと連携した権限制御を備えます。"
            "同社は金融および製造業を中心に導入を進める方針で、初年度は50社への提供を目標としています。"
        ),
    },
    {
        "title": "Contoso releases an evaluation toolkit for RAG applications",
        "publisher": "Contoso",
        "category": "generative-ai",
        "language": "en",
        "published_date": "2026-06-02T13:30:00Z",
        "content": (
            "Contoso published an open evaluation toolkit for retrieval augmented generation systems. "
            "The toolkit measures retrieval recall, citation accuracy, and answer groundedness against a "
            "labeled question set. Contoso says teams should treat retrieval quality and generation quality "
            "as separate metrics, because a fluent answer built on the wrong documents still fails the user."
        ),
    },
    {
        "title": "Contoso、AI利用ガイドラインを全社改定",
        "publisher": "Contoso",
        "category": "ai-governance",
        "language": "ja",
        "published_date": "2026-05-20T02:15:00Z",
        "content": (
            "Contosoは社内のAI利用ガイドラインを改定し、生成AIへの入力が禁止されるデータ区分を明確化しました。"
            "顧客の個人情報と未公開の財務情報は原則として入力禁止とし、例外申請の承認フローを新設しています。"
            "併せて、AI生成物のレビュー記録を12か月間保管することを義務付けました。"
        ),
    },
    {
        "title": "Contoso expands its GPU capacity in the Japan East region",
        "publisher": "Contoso",
        "category": "ai-infrastructure",
        "language": "en",
        "published_date": "2026-04-08T22:45:00Z",
        "content": (
            "Contoso announced additional GPU capacity for its Japan East footprint, targeting inference "
            "workloads that require in-country data residency. The company reported that queue times for "
            "batch inference jobs dropped by roughly 40 percent after the expansion."
        ),
    },
    {
        "title": "Fabrikam、RAG検索の精度改善に関する技術レポートを公開",
        "publisher": "Fabrikam",
        "category": "generative-ai",
        "language": "ja",
        "published_date": "2026-08-05T01:00:00Z",
        "content": (
            "Fabrikamは、RAG構成における検索精度の改善手法をまとめた技術レポートを公開しました。"
            "レポートでは、除外条件を自然言語のまま検索クエリに渡すと意図と逆の結果が返る場合があると指摘し、"
            "除外対象をメタデータのフィルターとして表現する設計を推奨しています。"
            "また、検索結果が不足した場合に条件を緩めて再検索する制御の有効性も報告されました。"
        ),
    },
    {
        "title": "Fabrikam Research compares hybrid and vector-only retrieval",
        "publisher": "Fabrikam",
        "category": "generative-ai",
        "language": "en",
        "published_date": "2026-07-29T10:20:00Z",
        "content": (
            "Fabrikam Research benchmarked hybrid retrieval against vector-only retrieval on an enterprise "
            "document set. Hybrid retrieval combined with a semantic reranker produced the highest top-5 "
            "accuracy, while vector-only retrieval performed worst on queries containing product codes and "
            "other exact-match tokens."
        ),
    },
    {
        "title": "Fabrikam、AIガバナンス委員会を設置",
        "publisher": "Fabrikam",
        "category": "ai-governance",
        "language": "ja",
        "published_date": "2026-06-18T04:40:00Z",
        "content": (
            "Fabrikamは、AIシステムの導入判断を審査するガバナンス委員会を設置しました。"
            "委員会は用途ごとにリスク区分を定め、高リスク用途については人による最終確認を必須としています。"
            "プレビュー段階の機能を本番業務に利用する場合は、代替手段の確保を条件に個別承認する運用です。"
        ),
    },
    {
        "title": "Fabrikam documents a checklist for AI vendor selection",
        "publisher": "Fabrikam",
        "category": "ai-governance",
        "language": "en",
        "published_date": "2026-05-06T08:05:00Z",
        "content": (
            "Fabrikam published a vendor selection checklist for AI services. The checklist asks buyers to "
            "confirm the general availability status of every dependency, the data residency guarantees, and "
            "the documented deprecation policy before signing a multi-year agreement."
        ),
    },
    {
        "title": "Northwind、社内ナレッジ検索を刷新し問い合わせを削減",
        "publisher": "Northwind",
        "category": "ai-industry",
        "language": "ja",
        "published_date": "2026-08-11T05:30:00Z",
        "content": (
            "Northwindは社内ナレッジ検索を刷新し、ヘルプデスクへの問い合わせ件数が前年同月比で27パーセント減少したと発表しました。"
            "検索対象を部門ごとに絞り込めるようにしたことが効果的だったとしています。"
            "一方で、古い規程が検索結果に残る問題が残っており、公開日によるフィルターの追加を検討しています。"
        ),
    },
    {
        "title": "Northwind Analytics reports on document chunking strategies",
        "publisher": "Northwind",
        "category": "generative-ai",
        "language": "en",
        "published_date": "2026-07-03T11:10:00Z",
        "content": (
            "Northwind Analytics compared fixed-size and structure-aware chunking across contracts and "
            "manuals. Structure-aware chunking that respects headings improved citation precision, because "
            "returned passages stayed inside a single clause instead of spanning two unrelated sections."
        ),
    },
    {
        "title": "Northwind、AI基盤の運用コストを可視化",
        "publisher": "Northwind",
        "category": "ai-infrastructure",
        "language": "ja",
        "published_date": "2026-06-25T07:00:00Z",
        "content": (
            "Northwindは、AI基盤の運用コストを用途別に可視化する仕組みを導入しました。"
            "検索処理と生成処理のコストを分離して計測した結果、全体費用の約6割が生成処理に起因していることが判明しています。"
            "同社は軽量モデルへの切り替えとキャッシュの活用でコスト最適化を進める方針です。"
        ),
    },
    {
        "title": "Northwind hardens access control for its internal AI assistant",
        "publisher": "Northwind",
        "category": "ai-security",
        "language": "en",
        "published_date": "2026-05-15T16:25:00Z",
        "content": (
            "Northwind added per-document access checks to its internal assistant after an audit found that "
            "retrieval could surface titles from restricted folders. Permissions are now evaluated at query "
            "time rather than at indexing time."
        ),
    },
    {
        "title": "AdventureWorks、製造ラインの異常検知にAIを適用",
        "publisher": "AdventureWorks",
        "category": "ai-industry",
        "language": "ja",
        "published_date": "2026-08-19T00:50:00Z",
        "content": (
            "AdventureWorksは、製造ラインの異常検知にAIモデルを適用し、検査工程の所要時間を短縮したと発表しました。"
            "過去3年分の検査記録を学習データとして利用し、目視検査では見落とされやすい微細な傷の検出精度が向上しています。"
            "同社は今後、検知結果の根拠を作業者に提示する仕組みの整備を進めます。"
        ),
    },
    {
        "title": "AdventureWorks Labs shares a prompt regression test method",
        "publisher": "AdventureWorks",
        "category": "generative-ai",
        "language": "en",
        "published_date": "2026-07-21T09:35:00Z",
        "content": (
            "AdventureWorks Labs described how it runs regression tests for prompts. Every prompt change is "
            "evaluated against a frozen question set, and a change is rejected when grounded accuracy drops "
            "even if reviewers prefer the new wording."
        ),
    },
    {
        "title": "AdventureWorks、AIモデルの調達方針を見直し",
        "publisher": "AdventureWorks",
        "category": "ai-governance",
        "language": "ja",
        "published_date": "2026-06-09T03:20:00Z",
        "content": (
            "AdventureWorksはAIモデルの調達方針を見直し、本番システムでは一般提供済みの機能のみを採用する原則を定めました。"
            "プレビュー機能は検証環境に限定して利用し、正式提供後に本番適用を判断します。"
            "この方針により、仕様変更に伴う手戻りの抑制を狙います。"
        ),
    },
    {
        "title": "AdventureWorks migrates batch inference to spot capacity",
        "publisher": "AdventureWorks",
        "category": "ai-infrastructure",
        "language": "en",
        "published_date": "2026-04-30T18:00:00Z",
        "content": (
            "AdventureWorks moved non-urgent batch inference to interruptible capacity and cut monthly compute "
            "spend by about a third. Jobs are checkpointed so an interruption restarts from the last completed "
            "shard rather than the beginning."
        ),
    },
    {
        "title": "WideWorldImporters、多言語検索の対応範囲を拡大",
        "publisher": "WideWorldImporters",
        "category": "ai-industry",
        "language": "ja",
        "published_date": "2026-08-22T06:10:00Z",
        "content": (
            "WideWorldImportersは、社内検索の多言語対応を拡大し、日本語と英語の文書を横断して検索できるようにしました。"
            "同一内容の文書が言語ごとに重複して表示される課題に対しては、統合処理で重複を排除する方式を採用しています。"
            "利用者からは、翻訳版よりも原文を優先して表示してほしいという要望が寄せられています。"
        ),
    },
    {
        "title": "WideWorldImporters reviews its AI incident response plan",
        "publisher": "WideWorldImporters",
        "category": "ai-security",
        "language": "en",
        "published_date": "2026-07-09T14:55:00Z",
        "content": (
            "WideWorldImporters updated its incident response plan to cover AI-specific failures, including "
            "prompt injection through indexed documents. Indexed content is now treated as untrusted input, "
            "and the assistant is not permitted to act on instructions found inside retrieved passages."
        ),
    },
    {
        "title": "WideWorldImporters、検索ログを用いた品質改善サイクルを構築",
        "publisher": "WideWorldImporters",
        "category": "generative-ai",
        "language": "ja",
        "published_date": "2026-06-30T23:05:00Z",
        "content": (
            "WideWorldImportersは、検索ログを用いた品質改善サイクルを構築しました。"
            "回答が得られなかった質問を週次で分類し、原因を「文書が存在しない」「検索で見つからない」「回答生成の失敗」に切り分けています。"
            "分析の結果、失敗の多くは文書の不足ではなく検索段階の取りこぼしに起因していました。"
        ),
    },
    {
        "title": "WideWorldImporters standardizes citation formats across assistants",
        "publisher": "WideWorldImporters",
        "category": "ai-governance",
        "language": "en",
        "published_date": "2026-05-27T12:40:00Z",
        "content": (
            "WideWorldImporters standardized how its assistants render citations. Every generated statement "
            "must link to a document identifier that a reviewer can open, and answers without a resolvable "
            "citation are withheld rather than shown without a source."
        ),
    },
]


def build_documents() -> list[dict[str, str]]:
    documents = []
    for index, article in enumerate(ARTICLES, start=1):
        doc_id = f"doc-{index:03d}"
        documents.append(
            {
                "id": doc_id,
                "title": article["title"],
                "content": article["content"],
                "publisher": article["publisher"],
                "category": article["category"],
                "language": article["language"],
                "published_date": article["published_date"],
                "url": f"https://example.invalid/articles/{doc_id}",
            }
        )
    return documents


def main() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    for existing in OUTPUT_DIR.glob("doc-*.json"):
        existing.unlink()

    documents = build_documents()
    for document in documents:
        path = OUTPUT_DIR / f"{document['id']}.json"
        path.write_text(
            json.dumps(document, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    publishers = sorted({doc["publisher"] for doc in documents})
    print(f"Wrote {len(documents)} documents to {OUTPUT_DIR}")
    print(f"Publishers: {', '.join(publishers)}")


if __name__ == "__main__":
    main()
