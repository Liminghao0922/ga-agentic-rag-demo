# Agentic RAG Debug Console

A side-by-side debugging tool for agentic retrieval on Azure AI Search. It runs
the same question through **two selectable modes at a time** and shows exactly
where they diverge: query planning, retrieval, results, model cost, and answer.

![Debug console](docs/images/console.png)

## Comparison modes

| Mode | API version | Query planning | Filter | Answer |
| --- | --- | --- | --- | --- |
| **Search GA API + Application** | `2026-04-01` | Application | Application | Application |
| **Search Service GA** | `2026-10-01` | Service (`messages`) | Optional explicit `filterAddOn` | Service (`answerSynthesis`) |
| **Search Service Preview** | `2026-11-01-preview` | Service (`messages`) | Optional explicit `filterAddOn` + query hints | Service (`answerSynthesis`) |

The default comparison is **October GA vs November Preview**, not application
planning vs service planning. Both service modes use the same model-backed KB,
source, question, reasoning effort, output mode and runtime/token/document
budgets. Only the API version and explicitly enabled Preview hints differ.
Neither mode calls the application's query planner or answer model.
Both default to **Direct comparison**; choose **Raw service behavior** to
reproduce the old unconstrained, potentially conversational request.
The equivalent output budget uses `maxOutputSizeInTokens` for GA and the
legacy `maxOutputSize` for Preview: the existing Preview endpoint rejects the
GA property name with HTTP 400. Each trace records the actual request body.

The existing `previewOnly` ID still denotes the October GA service mode.
`previewService` denotes November Preview. `PREVIEW_*` configuration keys seed
the shared service-side settings for compatibility. The older `gaApp` mode is
preserved, and is **not** the October GA service baseline.

### GA / Preview の除外検索を比較する

既存環境にモデル付きKBがあれば、インデックスの再作成や共有KB/KSの変更は不要です。
`run-local.settings.json` の `previewKnowledgeBase` をそのKBに設定して起動します。
新規環境は下の [Provisioning Azure resources](#provisioning-azure-resources) を参照してください。

```powershell
.\run-local.ps1 -Port 5087 -Planner rule -PreviewEffort low
```

`http://127.0.0.1:5087` の **Configuration > Service API** に比較用プリセットがあります。
プリセットは入力欄を設定するだけです。ヒントのプリセットは両側のreasoningを`medium`に揃えます。
**Compare** を押すと実際の検索・モデル呼び出しが発生します。

| プリセット | GA | Preview | 確認点 |
| --- | --- | --- | --- |
| GA vs Preview: no hints | 明示フィルターなし | `queryHintOverrides: {}` | ヒントなしの版間比較 |
| Preview publisher hints | 明示フィルターなし | `publisher` のfilter hint | `queryHintProcessing.generatedFilter` と除外文書の混入 |
| Explicit exclusion on both | `publisher ne 'Contoso'` | 同じ明示フィルター、ヒントなし | LLMの解釈に依存しない除外 |

すべて `Contoso以外のAI情報を集めて` を設定します。独自ユースケースでは質問、
`fieldValues`、`filterInstructions`、期待する除外publisherを変更してください。
`fieldValues` は例ではなく対象フィールドの許容値の網羅リストです。
Query hints欄は`filters`と`boosts`を編集できます。**空欄は保存済みヒントの継承**、
**`{}`はそのリクエストのみ全ヒントを置換して無効化**です。GAにはこのプロパティを送りません。
明示フィルターは両サービスモードに同じ値を送ります。
質問のサンプルボタンだけではQuery hintsは有効になりません。
**Service API > Preview publisher hints**を選び、JSONが実際の入力値として入ったことを確認してから
Compareしてください。プレースホルダーの説明文は送信されません。
ヘッダーにHint overrideの設定有無、結果に未指定・明示無効化・送信済み・GA非対応を表示します。
`previewQueryHints: null`かつ実際のリクエストに`queryHintOverrides`がない場合、
リクエスト単位のHintsは未設定です。「送信済みだがモデルが生成しなかった」場合と区別してください。

#### Query hints の設定例

質問には次の文を使います。

```text
Contoso以外のAI情報を集めて
```

**Configuration > Service API > Preview publisher hints**を選ぶと、次のJSONが
**Preview queryHintOverrides (JSON)**欄に入ります。手動で貼り付ける場合もこのオブジェクトだけを
入力してください。外側に`queryHintOverrides`というキーを付ける必要はありません。

```json
{
  "filters": [
    {
      "field": "publisher",
      "fieldValues": [
        "Contoso",
        "Fabrikam",
        "Northwind",
        "AdventureWorks",
        "WideWorldImporters"
      ],
      "filterInstructions": "Generate a publisher filter whenever the user explicitly names a publisher. Respect exclusions by using ne."
    }
  ]
}
```

`publisher`はサンプル索引のfilterableフィールド、`fieldValues`はその発行元の許容値です。
指示は「ユーザーが発行元を明示したらフィルターを生成し、除外には`ne`を使う」という意味で、
Contosoを固定的に除外する設定ではありません。boostと`autoConfiguration`は使っていません。

| 画面の設定 | 値 |
| --- | --- |
| Left / Right | Search Service GA / Search Service Preview |
| Service query mode | Direct comparison |
| Reasoning effort | medium |
| Explicit filterAddOn | 空欄（Hintsによる生成と明示フィルターを混同しないため） |
| Expected excluded publishers | Contoso（評価専用） |

JSONの実際の入力値が入っていることを確認して**Compare**を押します。Preview側だけに
`knowledgeSourceParams[].queryHintOverrides`として送信され、GA側には送信されません。
生成された場合、Previewのactivityには例えば次の情報が返ります。

```json
{
  "type": "searchIndex",
  "queryHintProcessing": {
    "generatedFilter": "publisher ne 'Contoso'"
  },
  "searchIndexArguments": {
    "filter": "publisher ne 'Contoso'"
  }
}
```

確認箇所はPreview側の**Hint-generated filters (activity)**と
**Retrieval rounds > Filter**です。上の**OData filter**はアプリが明示的に指定した条件なので、
この例では`none`でも正常です。Hintsはベストエフォートのため、上記の生成結果は毎回保証されません。

**Expected excluded publishers** は評価専用で、検索条件にはなりません。
返却referenceの`sourceData.publisher`で混入を判定し、該当文書のキーをJSONに記録します。
空結果・publisher不明は合格ではなく`inconclusive`です。`pass`も返却referenceの
publisher検査のみで、回答本文、本文中の他社への言及、関連文書の網羅性を保証しません。
JSONエクスポートには版、入力、ヒント、実行クエリー、生成フィルター、activity、
警告/エラー、コスト、比較結果が含まれます。
ヒントを送信しても生成filter/boostがactivityにない場合は、有効性未確認の警告を表示します。
Rawモードでは検索せず確認質問を返す場合もあります。下のDirectモードと区別して記録します。

### 検索せず確認質問を返す場合の対策

**Service query mode = Direct comparison**（既定）では、GA/Previewの両側へ同じ
非対話型コンテキストを先行する`assistant`メッセージとして追加します。
「接続済みの索引を検索してから回答する」「確認質問をしない」「期間・地域・言語が
未指定なら勝手な制約を追加しない」と指定し、元の`user`メッセージは変更しません。
ソースには`alwaysQuerySource: true`と`failOnError: true`を付けます。
前者はソース選択を必須にし、後者はソース障害を明示的な失敗として扱います。
`retrievalInstructions`を未対応のリクエストフィールドとして送ったり、共有KBへ
暗黙に保存したりしません。

`low`/`medium`のモデル計画とPreviewのQuery hintsは維持します。`minimal`への
自動切替、片側だけのクエリー書換え、成功するまでの再試行、モック文書の補充は行いません。
**Raw service behavior**は追加コンテキストと必須ソース指定を外す、旧挙動の観察用です。
この設定と実際の送信内容はJSONエクスポートおよびFull requestに記録します。

**Comparison ready**は、両側で実行クエリーが報告され、referenceが1件以上あり、
activityにエラーがない場合だけ表示します。追質問のみ・空結果・部分失敗は
**Comparison not ready**として両側の診断を残します。これは比較に必要な出力の確認で、
除外成功や関連性・網羅性の合格ではありません。

この制御でも任意の質問で非空結果を保証するものではありません。検索対象の文書がなければ
空が正しく、フィルターを勝手に緩めて埋めません。デモでは収録済みの記事に関する質問を使い、
両側がreadyであることを確認してから除外と検索品質を比較してください。

Directモードで同じ短い日本語質問を3回連続実行した実測では、両側とも毎回readyでした。
条件は`medium`/`extractiveData`、明示フィルターなし、Previewのみpublisher hintです。
GAの実行クエリー数は`10, 10, 10`、reference数は`10, 15, 12`、
Previewの実行クエリー数は`5, 5, 4`、reference数は`16, 16, 16`でした。
Previewは各回`publisher ne 'Contoso'`を生成しました。回答生成を含むブラウザー実行でも
両側の実行クエリー・reference・回答が返ることを確認しています。
これは今回の文書・モデルでの動作確認であり、将来の全実行を保証するものではありません。

**Directモード追加前の既存環境での実測（2026-12-01、各1回）**: 同一KB/ソースとモデル、
`medium`、`extractiveData`、実行予算30秒/6,000トークン/20文書で比較しました。

| 質問・条件 | GA: 返却reference / Contoso混入 | Preview: 返却reference / Contoso混入 |
| --- | --- | --- |
| `Contoso以外のAI情報を集めて`、GAはヒントなし、Previewはpublisher hint | 5 / 3 | 15 / 0 |
| 画面の英語「Search the indexed AI news articles ...」質問、両側に明示`filterAddOn`、Previewヒントなし | 16 / 0 | 10 / 0 |

1行目のPreview activityで`generatedFilter: "publisher ne 'Contoso'"`を確認しました。
一方、`low`の短い日本語質問ではPreviewが検索せず確認質問を返す実行もありました。
この実測は機能の動作確認であり、全質問での成功率や版間の関連性/性能の優劣は示しません。

関連性・再現性の評価では、同一質問を複数回実行し、混入件数だけでなく関連文書の
取りこぼし、引用、回答、レイテンシー、トークンを確認してください。`extractiveData`なら
回答生成を外して検索だけを比較できます。`low`と`medium`は両側で同じ値に揃えます。
共有KB/KSやモデルの変更が並行して行われない環境で比較してください。

### 「○○以外」に関係する機能

| 機能 | 2026-10-01 GA | 2026-11-01-preview | 用途と注意点 |
| --- | --- | --- | --- |
| `filterAddOn` | 対応 | 対応 | メタデータの厳密な除外。アプリ/利用者がOData条件を指定。複数条件はAND結合 |
| KSの`baseFilter` | 対応 | 対応 | 全呼び出しに共通の固定条件。`filterAddOn`はAND追加で、固定条件を緩めない。共有KSへの変更なので本デモのプリセットでは更新しない |
| `queryHints.filters` / `queryHintOverrides` | 非対応 | 対応 | 自然言語からフィルター生成を誘導。生成はベストエフォート、認可境界には使わない |
| filter hintの`autoConfiguration` | 非対応 | 対応 | 値をインデックスのfacetから取得。filterableかつfacetableが必要。保存済みヒント専用、リクエストoverrideでは不可。文書権限/Purviewラベル有効のインデックスでは不可 |
| `neverQuerySource` | 非対応 | 対応 | KBに接続されたソース全体をリクエスト単位で検索対象外にする。ソース内のpublisher除外とは別。全ソース除外は不可 |
| `retrievalInstructions` / `answerInstructions` | 対応 | 対応 | 前者は計画/ソース選択、後者は回答表現を誘導。検索結果からの厳密な除外の代替にはならない |
| query hintのboost | 非対応 | 対応 | 優先度・順位付け。`fieldValue`や`multiWordExpression`のboostは除外ではない |

GAの`alwaysQuerySource: false`や省略は「検索しない」という指定ではありません。
GAで固定的にソースを外す場合は別KBの構成などで制御し、共有KBを実験のたびに書き換えないでください。
`resultsProcessing`や`auto` reasoningもPreview機能ですが、除外を保証する機能ではありません。

Query hintsは`minimal`では動作しません。このUIは`messages`入力なので`low`/`medium`を使います。
保存済みfilter hintとGPT-4o/GPT-4.1系の組み合わせは非minimalでHTTP 400になり、
空/boostのみのoverrideでも回避できません。対応モデルを選ぶか保存済みfilter hintを除去します。
生成フィルターは **`baseFilter AND filterAddOn AND generatedFilter`** として適用されます。
ヒントによりフィルターが生成されたことをactivityで確認し、結果の混入も別途検査してください。

「Contoso発行以外」と「本文でContosoに触れる文書以外」は違います。後者を厳密に行うなら、
取り込み時にエンティティ/分類タグを付け、filterableなフィールドで除外する設計が必要です。
「機密文書以外」はLLMヒントではなく文書アクセス制御を使います。日付・カテゴリ・文書IDの
除外も、対応するfilterableメタデータへの条件で実現できます。

このデモが追加したPreview検証範囲は**リクエスト単位のquery hints/filter/boost**です。
facet自動設定、複数ソース除外、Microsoft Retriever 1、topic graphなどの構成・検証は含みません。
旧Previewでの下記測定値を、新しい2版の結果として扱わないでください。

公式仕様:
[Query hints](https://learn.microsoft.com/azure/search/agentic-knowledge-source-how-to-search-index#configure-query-hints-preview) /
[GA retrieve](https://learn.microsoft.com/azure/search/agentic-retrieval-how-to-retrieve#retrieve-with-2026-10-01-rest) /
[ソース除外](https://learn.microsoft.com/azure/search/agentic-retrieval-how-to-retrieve#exclude-a-knowledge-source-from-a-request) /
[GA KSスキーマ](https://learn.microsoft.com/rest/api/searchservice/knowledge-sources/create-or-update?view=rest-searchservice-2026-10-01&preserve-view=true) /
[Preview retrieve](https://learn.microsoft.com/rest/api/searchservice/knowledge-retrieval/retrieve?view=rest-searchservice-2026-11-01-preview&preserve-view=true)

## Historical application vs service comparison

Recorded against the bundled sample data with `Contoso以外のAI情報を集めて`,
using the old `2026-05-01-preview` service API. The service-side mode now uses
`2026-10-01`; these figures have not been re-measured against that GA version.

| | GA + Application | Service API Only |
| --- | --- | --- |
| Queries issued | `AI情報` (1) | 5 service-generated |
| OData filter | `publisher ne 'Contoso'` | none |
| Contoso in results | **0** | **4** |
| Model tokens inside Search | 0 | ~5,500 + ~7,400 reasoning |

**In these older runs without query hints, service-side query planning didn't
turn the exclusion into a filter.** This is not a claim about Preview query hints. The
generated queries also reach for entities absent from the corpus (`OpenAI`,
`Google DeepMind`, `Microsoft`), because the planner works from the question
alone rather than from the indexed content.

For deterministic exclusion, explicitly express the constraint as a metadata
filter rather than relying on model-driven planning — in **either** version.

## Historical measurements from the preview API

These observations were measured against `2026-05-01-preview`. They describe the
previous preview version and have not been re-measured against the current GA
`2026-10-01` API.

**`intents` alone does not skip service-side planning.** The reasoning effort
decides:

| `retrievalReasoningEffort` | Planning tokens | Queries actually executed |
| --- | --- | --- |
| `minimal` | 0 | exactly the 1 intent supplied |
| `low` | ~900 | 3, rewritten by the service |
| `medium` | ~3,300 | 5, rewritten by the service |

This is why a "service endpoint + application planning" hybrid was dropped from
the console: at anything above `minimal` the service silently replaces the
intents the application sent, so the mode does not mean what its name implies.

**Other quirks:**

- `minimal` is rejected with `messages` input: *"Messages input not supported when
  'minimal' reasoning effort is requested. Use intents input instead."*
- The old preview API reported `elapsedMs: 0` for every `searchIndex` activity;
  that measurement does not describe the current GA version.
- Preview behavior is **not deterministic**. Retrieval itself is: a plain semantic
  search and a GA `retrieve` with fixed intents each returned identical documents
  in identical order across 4 runs. The variance comes entirely from the LLM
  planner, which produced 2, 5, 10, and 0 queries across four runs of the same
  question. Prompt instructions reduce this substantially (see below).
- `maxOutputSizeInTokens` must be **greater than 5000**, in both versions.
- GPT-5 and later reject an explicit `temperature`; the client retries without it.

## Token accounting

Both sides of a comparison are metered, so the cost figures are symmetric:

- **Inside Search** — from the retrieve response's `activity` array
  (`modelQueryPlanning`, `agenticReasoning`, `modelAnswerSynthesis`).
- **In the application** — from the `usage` object on every Azure OpenAI chat
  completion the app makes for query planning and answer generation, broken out
  per call.

Reasoning tokens are billed, so they are included in the Search subtotal and also
shown on their own line. (`parse_activity`'s raw total omits them.)

Measured on the sample data for `Contoso以外のAI情報を集めて`:

| | GA + Application (LLM planner) | Service API Only |
| --- | --- | --- |
| Inside Search | 0 | 12,868 |
| In the application | 2,871 (2 calls) | 0 |
| **Total** | **2,871** | **12,868** |

The service-side mode cost roughly 4.5× more here, dominated by ~7,400 reasoning
tokens. Numbers vary between runs in the measured preview runs.

## Tuning the service's prompts

The service-side knowledge base exposes two prompt fields, editable from the
**Service API** tab:

| Field | Steers |
| --- | --- |
| `retrievalInstructions` | the service's query planner |
| `answerInstructions` | answer synthesis |

These are **knowledge base properties, not request parameters**, so applying them
edits a shared object that every caller sees until cleared. The console therefore
makes it an explicit action (*Load* / *Apply* / *Clear*) rather than something that
happens silently per run, and records the active instructions in every service-side
trace so an exported comparison stays reproducible. Writing them needs
`Search Service Contributor`.

### What they actually do — measured

**They reduce run-to-run variance.** Same question, 4 runs per strategy:

| Instructions | Result counts | Distinct doc sets | Excluded content returned |
| --- | --- | --- | --- |
| none | 14, 10, 16, 14 | 4 of 4 | 2, 3, 4, 3 |
| corpus scoping | 16, 16, 16, 16 | 2 of 4 | 4, 0, 0, 0 |
| deterministic recipe | 16, 16, 16, 16 | **1 of 4** | **0, 0, 0, 0** |

Constraining the output space — naming the corpus, fixing the query count, and
dictating the query format — made all four runs return the same documents. Both
presets are available in the UI.

The "deterministic recipe" preset works because it removes the planner's freedom:

```
Step 1: determine which publishers the user wants, excluding any named as unwanted.
Step 2: generate exactly one query per remaining publisher, formatted verbatim as
        '<PublisherName> AI' with no extra words, no years, and no other terms.
Step 3: issue those queries in alphabetical order of the publisher names.
Never generate any other query. Never ask a clarifying question.
```

Observed queries then became `AdventureWorks AI`, `Fabrikam AI`, `Northwind AI`,
`WideWorldImporters AI` — reproducible across runs.

**But it is not a guarantee.** One run still worded the queries differently, and the
model cannot be pinned to `temperature: 0` (GPT-5 and later reject it). This is
"much more stable", not "stable". Only a metadata filter is deterministic.

### Without instructions, the planner invents off-corpus queries

With no instructions the planner reached for `OpenAI`, `Google DeepMind`,
`Anthropic`, and `NVIDIA` — none of which exist in the indexed corpus. One run
returned zero references because the model asked a clarifying question instead of
searching.

## Running locally

```powershell
py -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt

# Point at your own resources (this file is gitignored)
Copy-Item run-local.settings.example.json run-local.settings.json
# edit it, then:
.\run-local.ps1
```

`run-local.ps1` seeds the UI, checks your `az login` session, and refuses ports
browsers block as unsafe. Resource names come from `run-local.settings.json`, an
explicit parameter, or `-Mock` — nothing environment-specific is committed.

```powershell
.\run-local.ps1 -Planner auto           # use the LLM planner
.\run-local.ps1 -Port 5065              # different port
.\run-local.ps1 -Mock                   # offline, GA mode only
```

## Quick start (no Azure resources)
Mock mode covers the application-side mode only — the service-side mode needs a
real service.
Select **Search GA API + Application** on both sides when comparing offline.

```powershell
py -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python data\generate_data.py

$env:MOCK_SEARCH="true"
$env:KNOWLEDGE_BASE_NAME="ga-agentic-rag-kb"
$env:KNOWLEDGE_SOURCE_NAME="ga-agentic-rag-source"
.\.venv\Scripts\python -m src.web  # http://127.0.0.1:5000
```

Mock mode answers retrieval from `data/docs` with the same response shape as the
real API. Ranking quality is **not** comparable — it uses keyword overlap, not the
semantic reranker.

## Debugging features

| Feature | What it answers |
| --- | --- |
| **Mode selectors** | How does responsibility placement change the outcome? |
| **Read index schema** | Which fields are actually filterable? Turns the filter field into a dropdown. |
| **Reference diff** | Which documents appear on only one side? |
| **Model cost panel** | What does each split of responsibility actually cost, in Search and in the app? |
| **Test retrieval / Test Azure OpenAI** | Is this a connectivity, permission, or naming problem? |
| **Export comparison JSON** | Share a reproducible case. |

Failures are translated into actionable diagnostics rather than raw HTTP errors —
401 vs 403 vs 404 each get a specific explanation, including which RBAC role is
missing.

## Configuration

All configuration lives in the browser, not on the server:

- Non-secret settings → `localStorage`
- Keys → `sessionStorage` (cleared when the tab closes)
- The server is stateless and stores nothing

Environment variables only **seed** the panel. See [DEPLOY.md](docs/DEPLOY.md).

### Credentials

**Managed identity is the default.** Deployed to Container Apps, no keys are
entered anywhere. API-key mode exists for local debugging.

| Capability | Role | Held by |
| --- | --- | --- |
| Retrieve from a knowledge base | `Search Index Data Reader` | app identity |
| Read the index schema (optional) | `Search Service Contributor` | app identity |
| Application-side LLM calls | `Cognitive Services OpenAI User` | app identity |
| **Service-side knowledge base LLM calls** | `Cognitive Services User` | **search service identity** |

The last row is easy to miss: the service-side knowledge base calls the model from
*inside* Azure AI Search, so the search service needs its own access.

### Endpoint allow-list

Since endpoints are typed into a web page, the server validates them against an
allow-list (`*.search.windows.net`, `*.openai.azure.com`,
`*.cognitiveservices.azure.com`) before any outbound call. Without this the
container would be an open forwarder. Extend via `EXTRA_ALLOWED_HOST_SUFFIXES`.

## Provisioning Azure resources

`setup/provision.py` creates the index, ingests the sample documents, creates the
knowledge source and both knowledge bases, then verifies exclusion filtering:

```powershell
$key = az search admin-key show --service-name <svc> --resource-group <rg> --query primaryKey -o tsv

py setup\provision.py --endpoint https://<svc>.search.windows.net --api-key $key `
    --mode indexer --storage-account <storage> --subscription <sub> --resource-group <rg> `
    --preview-model-endpoint https://<aoai>.openai.azure.com `
    --preview-model-deployment gpt-5-mini --preview-model-name gpt-5-mini
```

Use `--mode push` to skip Blob storage entirely. Omit the `--preview-*` flags to
create only the GA knowledge base. See [SETUP.md](docs/SETUP.md) for the manual steps.

## Sample data

`data/generate_data.py` writes 20 JSON documents to `data/docs` — 4 per publisher
(`Contoso`, `Fabrikam`, `Northwind`, `AdventureWorks`, `WideWorldImporters`), half
Japanese and half English, across five AI categories. One JSON file becomes one
blob and one search document, which keeps `publisher` a genuine filterable field
rather than text buried in the body.

Publisher names are single words on purpose, so `Contoso以外のAI情報` produces an
exclusion value matching the indexed value exactly. In production, map extracted
names to canonical values with an alias table before building the filter.

## Files

| File | Purpose |
| --- | --- |
| `src/web.py`, `src/templates/` | Stateless Flask API + UI |
| `src/modes.py` | Application + versioned service modes, normalized into one trace shape |
| `src/config.py` | Config validation, endpoint allow-list, secret redaction |
| `src/clients.py` | Search/OpenAI calls, managed identity, introspection, diagnostics |
| `src/preview_client.py` | Service-side retrieval and activity parsing |
| `src/app.py` | GA pipeline orchestration |
| `src/query_planner.py` | Rule-based and LLM query planners |
| `src/mock_search.py` | Offline stand-in for the retrieve API |
| `src/verify_setup.py` | Live setup verification |
| `tests/` | Offline unit tests |
| `docs/` | Setup/deployment guides and screenshots |
| `data/`, `setup/` | Sample dataset and Azure resource definitions |
| `deploy/` | Bicep + deployment script for Container Apps |

## Application-side query planning

`src/query_planner.py` provides two planners, selected with `QUERY_PLANNER` or the UI:

| Mode | Behavior |
| --- | --- |
| `rule` | Regex only. No LLM cost, no network call, fully deterministic. |
| `llm` | Azure OpenAI extracts topic/exclusions/time/sources/intents as JSON. Errors propagate. |
| `auto` | Tries the LLM, falls back to the regex planner on any failure. |

The LLM produces **structured plan data only** — it never writes the OData filter.
Every field is validated (type checks, length caps, max 3 intents, max 5
exclusions) and the application builds the filter itself with quote escaping and a
field-name allow-list.

## Other docs

- [SETUP.md](docs/SETUP.md) — create the index, indexer, and knowledge bases
- [DEPLOY.md](docs/DEPLOY.md) — Container Apps deployment, RBAC, and required hardening

Run Python entry points as modules from the repository root (`py -m src.web`,
`py -m src.app`, or `py -m src.verify_setup`). Keep `.env` and
`run-local.settings.json` at the root.

Local settings, `.env`, Azure deployment records (`.azure/`, `.copilot-azure/`),
private Bicep parameters, credentials, virtual environments, caches, logs and
build outputs are gitignored. Keep example settings and the synthetic sample
corpus under version control; do not add real customer documents to `data/docs`.

## Tests

```powershell
py -m unittest discover -s tests -p "test_*.py"
```

No Azure calls: the LLM planner uses an injected fake chat client, retrieval runs
against the mock backend, and service activity parsing is tested against a
recorded response shape.
