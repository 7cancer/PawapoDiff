import React, { useEffect, useState } from "react";
import { Api, PageContext, PageWorkspace } from "./ReviewTools";

type Props = {
  api: Api;
  download: (r: Response, name: string) => Promise<void>;
  job: string;
  context: PageContext;
  onCase: (id: string) => void;
  mapping: React.ReactNode;
};
const labels: Record<string, string> = {
  mapping: "日英対応付け",
  translation: "スライド翻訳",
  notes: "ノート翻訳",
  consistency: "表記ゆれ",
  layout: "レイアウト",
  terminology: "公式表記",
  overview: "全体・一貫性",
  verifier: "指摘検証",
};
const states: Record<string, string> = {
  accepted: "検証済み",
  rejected: "検証で除外",
  human: "人の確認待ち",
  open: "未確認",
  resolved: "対応済み",
  excluded: "手動で除外",
  confirmed: "確認済み",
};
const json = (value: unknown, method = "POST") => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(value),
});
export function Workbench({
  api,
  download,
  job,
  context,
  onCase,
  mapping,
}: Props) {
  const [config, setConfig] = useState<any>(null),
    [prompts, setPrompts] = useState<Record<string, string>>({}),
    [key, setKey] = useState(""),
    [saveKey, setSaveKey] = useState(false),
    [hasKey, setHasKey] = useState(false),
    [storage, setStorage] = useState("");
  const [cases, setCases] = useState<any[]>([]),
    [data, setData] = useState<any>({ runs: [], table: { entries: [] } }),
    [runId, setRunId] = useState(""),
    [preview, setPreview] = useState<any>(null);
  const [error, setError] = useState(""),
    [info, setInfo] = useState(""),
    [working, setWorking] = useState(false),
    [settingsOpen, setSettingsOpen] = useState(true);
  const [scope, setScope] = useState("page"),
    [filter, setFilter] = useState("all"),
    [agentFilter, setAgentFilter] = useState("all"),
    [pageRange, setPageRange] = useState(""),
    [reason, setReason] = useState("");
  const [severityFilter, setSeverityFilter] = useState("all");
  const [termOptions, setTermOptions] = useState({
    case_sensitive: true,
    space_sensitive: true,
    punctuation_sensitive: true,
  });
  const run = data.runs.find((r: any) => r.id === runId) || data.runs.at(-1);
  const activeRun = data.runs.find((r: any) =>
    ["queued", "running"].includes(r.status),
  );
  const running = !!activeRun;
  const connection = () => ({ ...config, api_key: key });
  async function refresh() {
    if (job) setData(await (await api(`jobs/${job}/harness`)).json());
  }
  async function reloadCases() {
    setCases((await (await api("workbench/cases")).json()).cases);
  }
  async function action(fn: () => Promise<void>) {
    setError("");
    setWorking(true);
    try {
      await fn();
    } catch (e) {
      setError(String(e));
    } finally {
      setWorking(false);
    }
  }
  useEffect(() => {
    let live = true;
    Promise.all([
      api("workbench/settings").then((r) => r.json()),
      api("workbench/cases").then((r) => r.json()),
    ])
      .then(([settings, list]) => {
        if (!live) return;
        setConfig(settings.config);
        setPrompts(settings.prompts);
        setHasKey(settings.has_saved_key);
        setSaveKey(settings.has_saved_key);
        setStorage(settings.storage);
        setCases(list.cases);
      })
      .catch((e) => {
        if (live) setError(String(e));
      });
    return () => {
      live = false;
    };
  }, []);
  useEffect(() => {
    setData({ runs: [], table: { entries: [] } });
    setRunId("");
    setPreview(null);
    setError("");
    if (!job) return;
    let live = true;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const value = await (await api(`jobs/${job}/harness`)).json();
        if (!live) return;
        setData(value);
        if (
          value.runs.some((r: any) => ["queued", "running"].includes(r.status))
        )
          timer = setTimeout(poll, 900);
      } catch (e) {
        if (live) setError(String(e));
      }
    }
    poll();
    reloadCases().catch((e) => setError(String(e)));
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [job]);
  useEffect(() => {
    if (!job || !running) return;
    let live = true;
    const timer = setInterval(() => {
      api(`jobs/${job}/harness`)
        .then((r) => r.json())
        .then((d) => {
          if (live) setData(d);
        })
        .catch((e) => {
          if (live) setError(String(e));
        });
    }, 1000);
    return () => {
      live = false;
      clearInterval(timer);
    };
  }, [job, running]);
  function change(name: string, value: any) {
    setConfig((c: any) => ({ ...c, [name]: value }));
  }
  const issues: any[] = Array.from(
    new Map(
      (run?.tasks || [])
        .flatMap((t: any) => t.issues || [])
        .map((i: any) => [i.id, i]),
    ).values(),
  ) as any[];
  const visible = issues.filter(
    (i) =>
      !i.duplicate_of &&
      (filter === "all" || i.status === filter || i.review_status === filter) &&
      (agentFilter === "all" || i.agent === agentFilter) &&
      (severityFilter === "all" || i.severity === severityFilter),
  );
  const counts: Record<number, number> = {};
  visible.forEach((i) => {
    if (i.page) counts[i.page] = (counts[i.page] || 0) + 1;
  });
  async function setIssue(issue: any, state: string) {
    await api(
      `jobs/${job}/harness/${run.id}/issues/${issue.id}`,
      json({ state, reason }, "PUT"),
    );
    await refresh();
  }
  function issueTable(items: any[]) {
    return items.length ? (
      <div className="scroll-table">
        <table className="issue-table">
          <thead>
            <tr>
              <th>ページ・分類・状態</th>
              <th>指摘・根拠</th>
              <th>JP / EN・修正案</th>
              <th>確認</th>
            </tr>
          </thead>
          <tbody>
            {items.map((i) => (
              <tr key={i.id}>
                <td>
                  <button
                    onClick={() => {
                      context.onPageChange(i.page);
                      setScope("page");
                    }}
                  >
                    {i.page}ページ
                  </button>
                  <p>
                    {labels[i.agent]} ·{" "}
                    {i.scope === "notes" ? "ノート" : "スライド"}
                  </p>
                  <p>
                    {i.severity} / {states[i.status]} /{" "}
                    {states[i.review_status]}
                  </p>
                  {i.table_row && <p>対応表 {i.table_row}行</p>}
                </td>
                <td>
                  <strong>{i.description}</strong>
                  <p className="preserve">{i.evidence}</p>
                  <p>{i.verification_reason}</p>
                  <details>
                    <summary>検証・再検査履歴</summary>
                    <pre>{JSON.stringify(i.history, null, 2)}</pre>
                    <p>
                      追加検査 {i.recheck_count}回 / 箇所 {i.location} /
                      関連指摘 {i.related_ids?.length || 0}件
                    </p>
                  </details>
                </td>
                <td>
                  <div className="preserve">JP: {i.source}</div>
                  <div className="preserve">EN: {i.target || "（なし）"}</div>
                  <p>修正案: {i.suggestion || "確認してください"}</p>
                </td>
                <td>
                  <select
                    aria-label={`確認状態 ${i.id}`}
                    value={i.review_status}
                    disabled={working || running}
                    onChange={(e) => action(() => setIssue(i, e.target.value))}
                  >
                    {["open", "confirmed", "resolved", "excluded"].map((s) => (
                      <option key={s} value={s}>
                        {states[s]}
                      </option>
                    ))}
                  </select>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    ) : (
      <p>
        表示対象の指摘はありません。未実行・失敗タスクがある場合は検査完了を意味しません。
      </p>
    );
  }
  async function start() {
    const pages = pageRange.trim()
      ? pageRange.split(",").flatMap((part) => {
          const m = part.trim().match(/^(\d+)(?:-(\d+))?$/);
          if (!m) throw Error("ページ範囲は1-5,8の形式です。");
          const a = +m[1],
            b = +(m[2] || m[1]);
          if (a < 1 || b < a || b - a > 999)
            throw Error("ページ範囲が不正です。");
          return Array.from({ length: b - a + 1 }, (_, i) => a + i);
        })
      : [];
    const value = await (
      await api(`jobs/${job}/harness`, json({ ...connection(), pages }))
    ).json();
    setRunId(value.id);
    setScope("page");
    setSettingsOpen(false);
    context.onPageChange(pages.length ? Math.min(...pages) : 1);
    await refresh();
  }
  if (!config)
    return (
      <section className="panel">
        <h2>検査ワークベンチ</h2>
        {error ? (
          <p role="alert" className="error">
            {error}
          </p>
        ) : (
          <p>設定を読み込み中…</p>
        )}
      </section>
    );
  return (
    <section className="panel workbench">
      <h2>検査ワークベンチ</h2>
      <button
        onClick={() =>
          action(async () =>
            download(await api("workbench/guide"), "Workbench-guide.md"),
          )
        }
      >
        vLLM・検査の手順を保存
      </button>
      <p>
        日英PPTXを読み込み、担当別の検査・指摘検証を実行します。案件・対応付け・確認状態はこのPCに保存されます。
      </p>
      <details>
        <summary>保存した案件・保存先</summary>
        <p>保存先: {storage}</p>
        <p>
          案件を削除するとPPTX・画像・検査履歴を削除します。接続設定は残ります。
        </p>
        <button onClick={() => action(reloadCases)}>案件一覧を更新</button>
        {cases.map((c) => (
          <div className="toolbar" key={c.id}>
            <button disabled={running || working} onClick={() => onCase(c.id)}>
              {c.name} · {c.pages}ページ · {c.status}
            </button>
            <button
              disabled={running || working || c.id === job}
              onClick={() =>
                action(async () => {
                  if (
                    !window.confirm(
                      "この案件の原本コピー・画像・全履歴を削除しますか？",
                    )
                  )
                    return;
                  await api(`workbench/cases/${c.id}`, { method: "DELETE" });
                  await reloadCases();
                })
              }
            >
              案件を削除
            </button>
          </div>
        ))}
      </details>
      <details
        open={settingsOpen}
        onToggle={(e) => setSettingsOpen(e.currentTarget.open)}
      >
        <summary>初回設定・vLLM接続・担当設定</summary>
        <div className="settings-grid">
          <label>
            vLLM接続先URL
            <input
              value={config.base_url}
              onChange={(e) => change("base_url", e.target.value)}
              placeholder="http://サーバー名:8000/v1"
            />
          </label>
          <label>
            配信モデル名
            <input
              value={config.model}
              onChange={(e) => change("model", e.target.value)}
            />
          </label>
          <label>
            モデルリビジョン（任意）
            <input
              value={config.model_revision}
              onChange={(e) => change("model_revision", e.target.value)}
            />
          </label>
          <label>
            vLLM APIキー
            <input
              type="password"
              autoComplete="off"
              value={key}
              onChange={(e) => setKey(e.target.value)}
            />
          </label>
          <label>
            <input
              type="checkbox"
              checked={saveKey}
              onChange={(e) => setSaveKey(e.target.checked)}
            />
            APIキーをWindowsで保護して保存
          </label>
          <label>
            <input
              type="checkbox"
              checked={config.vision}
              onChange={(e) => change("vision", e.target.checked)}
            />
            この配信モデルで画像入力を使用する
          </label>
          {[
            ["timeout", "担当検査の応答待ち上限（秒）", 5, 86400],
            ["max_tokens", "担当検査の出力トークン上限", 256, 8192000],
            ["concurrency", "同時実行数", 1, 4],
            ["max_rechecks", "追加再検査上限", 0, 5],
            ["network_retries", "通信再試行上限", 0, 2],
          ].map(([name, label, min, max]) => (
            <label key={name}>
              {label}
              <input
                type="number"
                min={min}
                max={max}
                value={config[name]}
                onChange={(e) => change(String(name), +e.target.value)}
              />
            </label>
          ))}
          <label>
            検査ページ範囲（空欄で全ページ）
            <input
              value={pageRange}
              onChange={(e) => setPageRange(e.target.value)}
              placeholder="1-5,8"
            />
          </label>
        </div>
        <p>
          {hasKey
            ? "このPCに保護済みキーがあります。キー欄が空の場合、同じ接続先に限り利用します。"
            : "APIキーは保存しない限り画面のメモリ内だけで保持します。"}
        </p>
        <div className="toolbar">
          <button
            disabled={working || running}
            onClick={() =>
              action(async () => {
                const value = await (
                  await api(
                    "workbench/settings",
                    json({ ...connection(), save_key: saveKey }, "PUT"),
                  )
                ).json();
                setHasKey(value.has_saved_key);
                setInfo("このPCに設定を保存しました。");
              })
            }
          >
            設定をこのPCに保存
          </button>
          <button
            disabled={working || running}
            onClick={() =>
              action(async () => {
                const result = await (
                  await api("workbench/probe", json(connection()))
                ).json();
                setInfo(result.message);
              })
            }
          >
            接続・文章／画像入力をテスト
          </button>
        </div>
        <p>
          モデルは別途vLLMで配信してください。
          <a
            href="https://huggingface.co/Qwen/Qwen3.8-Flash-Next"
            target="_blank"
            rel="noreferrer"
          >
            モデル公式情報
          </a>{" "}
          ／{" "}
          <a
            href="https://recipes.vllm.ai/Qwen/Qwen3.8-Flash-Next"
            target="_blank"
            rel="noreferrer"
          >
            vLLM公式手順
          </a>
          。配信名はサーバーのserved-model-nameに合わせます。
        </p>
        <fieldset>
          <legend>担当する検査</legend>
          {Object.entries(labels)
            .filter(([name]) => name !== "verifier")
            .map(([name, label]) => (
              <label key={name}>
                <input
                  type="checkbox"
                  checked={config.tasks.includes(name)}
                  onChange={(e) =>
                    change(
                      "tasks",
                      e.target.checked
                        ? [...config.tasks, name]
                        : config.tasks.filter((t: string) => t !== name),
                    )
                  }
                />
                {label}
              </label>
            ))}
        </fieldset>
        <details>
          <summary>担当別の既定／カスタムプロンプト</summary>
          {Object.entries(prompts).map(([role, text]) => (
            <label key={role}>
              {labels[role]}
              <textarea
                rows={4}
                maxLength={50000}
                value={config.prompts[role] ?? text}
                onChange={(e) =>
                  change("prompts", {
                    ...config.prompts,
                    [role]: e.target.value,
                  })
                }
              />
              <button
                onClick={() => {
                  const copy = { ...config.prompts };
                  delete copy[role];
                  change("prompts", copy);
                }}
              >
                既定に戻す
              </button>
            </label>
          ))}
        </details>
      </details>
      {job && (
        <details>
          <summary>公式表記の対応表（CSV／Excel）</summary>
          <button
            onClick={() =>
              action(async () =>
                download(
                  await api("workbench/term-template"),
                  "official-terms-template.csv",
                ),
              )
            }
          >
            対応表のCSVひな型を保存
          </button>
          <p>
            列: 日本語表記 / 正式な英語表記 / 許容する別表記。別表記は |
            または改行区切り。最大5MB・5000行。
          </p>
          {Object.entries(termOptions).map(([name, value]) => (
            <label key={name}>
              <input
                type="checkbox"
                checked={value}
                onChange={(e) => {
                  setTermOptions({ ...termOptions, [name]: e.target.checked });
                  setPreview(null);
                }}
              />
              {
                (
                  {
                    case_sensitive: "大文字小文字を区別",
                    space_sensitive: "空白を区別",
                    punctuation_sensitive: "記号を区別",
                  } as any
                )[name]
              }
            </label>
          ))}
          <label>
            公式表記の対応表ファイル
            <input
              type="file"
              accept=".csv,.xlsx"
              disabled={working || running}
              onChange={(e) => {
                const file = e.target.files?.[0];
                if (file)
                  action(async () => {
                    const params = new URLSearchParams({
                      filename: file.name,
                      ...Object.fromEntries(
                        Object.entries(termOptions).map(([k, v]) => [
                          k,
                          String(v),
                        ]),
                      ),
                    });
                    setPreview(
                      await (
                        await api(`jobs/${job}/term-table/preview?${params}`, {
                          method: "POST",
                          body: file,
                        })
                      ).json(),
                    );
                  });
              }}
            />
          </label>
          <p>
            適用済み: {data.table.entries.length}件 {data.table.filename || ""}
          </p>
          {preview && (
            <>
              <p>プレビュー {preview.entries.length}件</p>
              {preview.errors.map((e: any) => (
                <p role="alert" className="error" key={e.row}>
                  {e.row}行: {e.message}
                </p>
              ))}
              <div className="scroll-table">
                <table>
                  <thead>
                    <tr>
                      <th>行</th>
                      <th>JP</th>
                      <th>正式EN</th>
                      <th>許容表記</th>
                    </tr>
                  </thead>
                  <tbody>
                    {preview.entries.slice(0, 100).map((t: any) => (
                      <tr key={t.row}>
                        <td>{t.row}</td>
                        <td>{t.source}</td>
                        <td>{t.target}</td>
                        <td>{t.aliases.join(" | ")}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {preview.entries.length > 100 && (
                <p>先頭100件を表示しています。</p>
              )}
              <button
                disabled={working || running || !!preview.errors.length}
                onClick={() =>
                  action(async () => {
                    await api(
                      `jobs/${job}/term-table`,
                      json({ revision: preview.revision }, "PUT"),
                    );
                    setPreview(null);
                    await refresh();
                  })
                }
              >
                対応表を検査に適用
              </button>
            </>
          )}
          {!!data.table.entries.length && (
            <button
              disabled={working || running}
              onClick={() =>
                action(async () => {
                  await api(`jobs/${job}/term-table`, { method: "DELETE" });
                  await refresh();
                })
              }
            >
              対応表を解除
            </button>
          )}
        </details>
      )}
      <div className="toolbar">
        {job && !run && context.renderStatus !== "done" && (
          <button
            disabled={working || context.renderStatus === "running"}
            onClick={() => action(context.onRender)}
          >
            {context.renderStatus === "running"
              ? "画像を生成中…"
              : "検査用のJP/EN画像を生成"}
          </button>
        )}
        <button
          disabled={!job || working || running || !config.tasks.length}
          onClick={() => action(start)}
        >
          担当別の検査を開始
        </button>
        {running && (
          <button
            disabled={working}
            onClick={() =>
              action(async () => {
                await api(`jobs/${job}/harness/${activeRun.id}`, {
                  method: "DELETE",
                });
                await refresh();
              })
            }
          >
            検査を中止
          </button>
        )}
        {run &&
          !running &&
          ["partial", "cancelled", "interrupted"].includes(run.status) && (
            <button
              disabled={working}
              onClick={() =>
                action(async () => {
                  await api(
                    `jobs/${job}/harness/${run.id}/retry`,
                    json({ api_key: key }),
                  );
                  await refresh();
                })
              }
            >
              未完了タスクだけ再実行
            </button>
          )}
        {run &&
          ["csv", "json"].map((format) => (
            <button
              key={format}
              onClick={() =>
                action(async () =>
                  download(
                    await api(
                      `jobs/${job}/harness/${run.id}/export?format=${format}`,
                    ),
                    `review-issues.${format}`,
                  ),
                )
              }
            >
              全件{format.toUpperCase()}を保存
            </button>
          ))}
      </div>
      {!job && <p>上で日英PPTXを読み込むか、保存した案件を開いてください。</p>}
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      {info && <p role="status">{info}</p>}
      {run && (
        <>
          <div className="toolbar">
            <label>
              検査履歴
              <select value={run.id} onChange={(e) => setRunId(e.target.value)}>
                {data.runs.map((r: any) => (
                  <option key={r.id} value={r.id}>
                    {new Date(r.created_at * 1000).toLocaleString()} ·{" "}
                    {r.status}
                  </option>
                ))}
              </select>
            </label>
            <span aria-live="polite">
              {run.status}: {run.message}
            </span>
          </div>
          {run.stale && (
            <p role="alert" className="error">
              対応付け・対応表が変更されています。この結果は変更前の履歴です。新しい検査を開始してください。
            </p>
          )}
          <details>
            <summary>担当タスクの進行・失敗・再検査履歴</summary>
            <ul>
              {run.tasks.map((t: any) => (
                <li key={t.id}>
                  {t.page ? `${t.page}ページ` : "全体"} / {labels[t.role]} /{" "}
                  {t.status}
                  {t.cached ? "（結果再利用）" : ""} · {t.message}
                  <details>
                    <summary>担当の出力履歴</summary>
                    <pre>{JSON.stringify(t.history, null, 2)}</pre>
                  </details>
                </li>
              ))}
            </ul>
          </details>
          <div className="toolbar">
            <button
              aria-pressed={scope === "page"}
              onClick={() => setScope("page")}
            >
              ページ別イシュー
            </button>
            <button
              aria-pressed={scope === "global"}
              onClick={() => setScope("global")}
            >
              全体・一貫性イシュー
            </button>
            <label>
              状態で絞り込み
              <select
                value={filter}
                onChange={(e) => setFilter(e.target.value)}
              >
                <option value="all">すべて</option>
                {Object.entries(states).map(([s, label]) => (
                  <option key={s} value={s}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
            <label>
              担当で絞り込み
              <select
                value={agentFilter}
                onChange={(e) => setAgentFilter(e.target.value)}
              >
                <option value="all">すべて</option>
                {Object.entries(labels).map(([s, label]) => (
                  <option key={s} value={s}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
            <label>
              重要度で絞り込み
              <select
                value={severityFilter}
                onChange={(e) => setSeverityFilter(e.target.value)}
              >
                <option value="all">すべて</option>
                {["high", "medium", "low"].map((s) => (
                  <option key={s} value={s}>
                    {s}
                  </option>
                ))}
              </select>
            </label>
            <label>
              確認・除外の理由
              <input
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                maxLength={2000}
              />
            </label>
          </div>
          {scope === "global" ? (
            issueTable(
              visible.filter((i) =>
                ["consistency", "overview"].includes(i.agent),
              ),
            )
          ) : (
            <PageWorkspace
              context={context}
              counts={counts}
              mapping={mapping}
              noteContent={issueTable(
                visible.filter(
                  (i) =>
                    i.page === context.page &&
                    i.scope === "notes" &&
                    !["consistency", "overview"].includes(i.agent),
                ),
              )}
            >
              {issueTable(
                visible.filter(
                  (i) =>
                    i.page === context.page &&
                    i.scope !== "notes" &&
                    !["consistency", "overview"].includes(i.agent),
                ),
              )}
            </PageWorkspace>
          )}
        </>
      )}
    </section>
  );
}
