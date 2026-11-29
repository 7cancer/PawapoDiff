import { test, expect, Page } from "@playwright/test";
import { execFileSync } from "node:child_process";
import path from "node:path";
const folder = path.resolve("test-results/demo-input");
const python =
  process.platform === "win32"
    ? path.resolve("../.venv/Scripts/python.exe")
    : path.resolve("../.venv/bin/python");
test.beforeAll(() => {
  execFileSync(python, [path.resolve("../scripts/create-demo.py"), folder]);
  execFileSync(python, [
    "-c",
    `from pptx import Presentation\nfrom pptx.util import Pt\np=Presentation(r'${folder}/demo-en.pptx')\np.slides[0].shapes[0].left+=Pt(4)\np.slides[0].shapes[2].text_frame.paragraphs[0].runs[0].font.bold=True\np.slides[0].shapes[3].left+=Pt(4)\np.slides[0].shapes[3].text_frame.paragraphs[0].runs[0].font.bold=True\np.save(r'${folder}/demo-en.pptx')`,
  ]);
});
async function upload(page: Page, mode: string) {
  await page.goto("/#token=browser-test-token");
  await page.getByRole("button", { name: mode, exact: true }).click();
  await page
    .locator("input[type=file]")
    .nth(0)
    .setInputFiles(path.join(folder, "demo-ja.pptx"));
  await page
    .locator("input[type=file]")
    .nth(1)
    .setInputFiles(path.join(folder, "demo-en.pptx"));
  await page.getByRole("button", { name: "比較を開始" }).click();
  await expect(page.getByRole("button", { name: "比較を開始" })).toBeEnabled({
    timeout: 30000,
  });
}

test("real PPTX in Web consistency view; CSV download; LLM protocols and custom prompts", async ({
  page,
}) => {
  await upload(page, "表記ゆれ検知");
  await expect(
    page.getByRole("heading", { name: "表記ゆれ検知", exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("cell", { name: "Sales", exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("cell", {
      name: "Revenue grew year over year.",
      exact: true,
    }),
  ).toBeVisible();
  await page
    .getByRole("button", { name: "画像を生成してページ確認", exact: true })
    .click();
  await expect(
    page.getByRole("img", { name: "JPスライド 1ページ", exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("img", { name: "ENスライド 1ページ", exact: true }),
  ).toBeVisible();
  let releaseImages!: () => void;
  const imageGate = new Promise<void>((resolve) => {
    releaseImages = resolve;
  });
  await page.route(/\/images\/(left|right|diff)\/2$/, async (route) => {
    await imageGate;
    await route.continue();
  });
  await page.getByRole("button", { name: "次のページ", exact: true }).click();
  // A new page must not temporarily reuse the previous page's blob images.
  await expect(
    page.getByRole("img", { name: "JPスライド 1ページ", exact: true }),
  ).toHaveCount(0);
  await expect(
    page.getByText("画像を読み込み中…", { exact: true }),
  ).toHaveCount(2);
  releaseImages();
  await expect(
    page.getByRole("cell", { name: "Revenue", exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("img", { name: "JPスライド 2ページ", exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("img", { name: "ENスライド 2ページ", exact: true }),
  ).toBeVisible();
  await expect(page.locator(".notes-pair")).toContainText(
    "Sales increased year on year.",
  );
  await expect(page.locator(".notes-pair")).not.toContainText(
    "Revenue grew year over year.",
  );
  const download = page.waitForEvent("download");
  await page
    .getByRole("button", {
      name: "発表者ノート比較をダウンロード",
      exact: true,
    })
    .click();
  expect((await download).suggestedFilename()).toBe("speaker-notes.csv");
  await page.screenshot({
    path: "test-results/consistency-web.png",
    fullPage: true,
  });
  await page.getByRole("button", { name: "LLMレビュー", exact: true }).click();
  const guideDownload = page.waitForEvent("download");
  await page
    .getByRole("button", { name: "Ollamaの動作手順を保存", exact: true })
    .click();
  expect((await guideDownload).suggestedFilename()).toBe("Ollama-guide.md");
  const diagnosticDownload = page.waitForEvent("download");
  await page
    .getByRole("button", { name: "診断ログを保存", exact: true })
    .click();
  expect((await diagnosticDownload).suggestedFilename()).toBe(
    "PawapoDiff-diagnostics.zip",
  );

  await page
    .getByLabel("接続先URL", { exact: true })
    .fill("http://127.0.0.1:8786");
  await page.getByRole("button", { name: "モデル一覧・接続確認" }).click();
  await expect(page.getByLabel("モデル名", { exact: true })).toHaveValue(
    "fixture-vision",
  );
  await page.getByRole("button", { name: "モデルの画像対応を確認" }).click();
  await expect(
    page.getByLabel("選択したモデルは画像入力に対応している"),
  ).toBeChecked();
  await page.getByLabel("出力トークン上限", { exact: true }).fill("8192000");
  await page.getByLabel("応答待ち上限（秒）", { exact: true }).fill("86400");
  await page.getByText("既定／カスタムプロンプト", { exact: true }).click();
  // Fill the task-specific prompt without changing the task checkbox.
  await page
    .locator(".llm-panel details")
    .filter({
      has: page.locator(":scope > summary", {
        hasText: "既定／カスタムプロンプト",
      }),
    })
    .locator("textarea")
    .nth(1)
    .fill("カスタム用語検査。根拠とページ番号を提示。");
  await page
    .getByRole("button", { name: "LLM検査を開始", exact: true })
    .click();
  await expect(page.getByText("done: 完了", { exact: false })).toBeVisible({
    timeout: 20000,
  });
  await expect(
    page.getByText("API接続テスト応答（実LLMではありません）").first(),
  ).toBeVisible();
  const currentResults = page.locator(".page-workspace .review-result");
  await expect(currentResults).toHaveCount(2);
  await expect(page.locator(".page-workspace")).toContainText(
    "発表者ノート比較 1ページ",
  );
  await expect(page.locator(".page-workspace")).not.toContainText(
    "発表者ノート比較 2ページ",
  );
  await page.getByRole("button", { name: "次のページ", exact: true }).click();
  await expect(page.locator(".page-workspace")).toContainText(
    "発表者ノート比較 2ページ",
  );
  await expect(page.locator(".page-workspace")).not.toContainText(
    "発表者ノート比較 1ページ",
  );
  await expect(page.locator(".notes-pair")).toContainText(
    "Sales increased year on year.",
  );
  await page
    .getByRole("button", { name: "全体・一貫性レビュー（1件）", exact: true })
    .click();
  await expect(
    page
      .getByRole("region", { name: "全体レビュー", exact: true })
      .locator(".review-result"),
  ).toHaveCount(1);
  await expect(page.locator(".page-workspace")).toHaveCount(0);
  await page
    .getByRole("button", { name: "ページ別レビュー", exact: true })
    .click();
  const resultDownload = page.waitForEvent("download");
  await page
    .getByRole("button", { name: "結果・使用プロンプトを保存" })
    .click();
  const saved = await resultDownload;
  expect(saved.suggestedFilename()).toBe("llm-review.json");
  const stream = await saved.createReadStream();
  const buffers: Buffer[] = [];
  for await (const chunk of stream!) buffers.push(chunk);
  const review = JSON.parse(Buffer.concat(buffers).toString("utf-8"));
  expect(review.max_tokens).toBe(8192000);
  expect(
    review.results
      .filter((r: any) => r.task === "translation")
      .map((r: any) => r.page),
  ).toEqual([1, 2, 3, 4]);
  expect(
    review.results
      .filter((r: any) => r.task === "notes")
      .map((r: any) => r.page),
  ).toEqual([1, 2, 3, 4]);
  await page.screenshot({
    path: "test-results/llm-review-web.png",
    fullPage: true,
  });
});

test("diff categories and manual mapping update the real comparison; notes are download-only", async ({
  page,
}) => {
  await upload(page, "差分比較");
  await expect(
    page.getByRole("heading", { name: "発表者ノート・日英比較" }),
  ).toHaveCount(0);
  await expect(page.locator(".changes .badge.format")).toHaveCount(1);
  await expect(page.locator(".changes .badge.layout")).toHaveCount(1);
  await page.getByLabel("書式のみ", { exact: true }).uncheck();
  await expect(page.locator(".changes .badge.format")).toHaveCount(0);
  await expect(page.locator(".changes .badge.layout")).toHaveCount(1);
  await page.getByLabel("位置・サイズ・回転のみ", { exact: true }).uncheck();
  await expect(page.locator(".changes .badge.layout")).toHaveCount(0);
  await expect(page.locator(".changes .badge.mixed")).toHaveCount(1);
  await page
    .getByText("このページの対応付けを手動設定", { exact: true })
    .click();
  await page.getByLabel("対応先 3", { exact: true }).selectOption("__none");
  await page.getByRole("button", { name: "対応付けを適用" }).click();
  await expect(page.getByLabel("対応先 3", { exact: true })).toHaveValue(
    "__none",
  );
  await expect(
    page.getByText("プレースホルダー削除", { exact: true }).first(),
  ).toBeVisible();
  await page
    .getByRole("button", { name: "このページを自動判定に戻す" })
    .click();
  await expect(page.getByLabel("対応先 3", { exact: true })).toHaveValue(
    "__auto",
  );
  await page.screenshot({
    path: "test-results/diff-mapping-web.png",
    fullPage: true,
  });
});

test("consistency image generation errors are visible and can be retried", async ({
  page,
}) => {
  await upload(page, "表記ゆれ検知");
  await page.route(/\/api\/jobs\/[^/]+\/render$/, (route) =>
    route.fulfill({
      status: 400,
      contentType: "application/json",
      body: JSON.stringify({ detail: "PowerPointを起動できませんでした" }),
    }),
  );
  await page
    .getByRole("button", { name: "画像を生成してページ確認", exact: true })
    .click();
  await expect(page.getByRole("alert")).toContainText(
    "PowerPointを起動できませんでした",
  );
  await expect(
    page.getByRole("button", { name: "画像を生成してページ確認", exact: true }),
  ).toBeEnabled();
});

test("Ollama defaults to Qwen3-VL 8B and preserves an explicitly selected installed model", async ({
  page,
}) => {
  await page.goto("/#token=browser-test-token");
  await page.getByRole("button", { name: "LLMレビュー", exact: true }).click();
  const model = page.getByLabel("モデル名", { exact: true });
  await expect(model).toHaveValue("qwen3-vl:8b");
  await page.route("**/api/llm/models", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        models: [{ id: "other-model" }, { id: "qwen3-vl:8b" }],
      }),
    }),
  );
  await page
    .getByRole("button", { name: "モデル一覧・接続確認", exact: true })
    .click();
  await expect(model).toHaveValue("qwen3-vl:8b");
  await model.fill("other-model");
  await page
    .getByRole("button", { name: "モデル一覧・接続確認", exact: true })
    .click();
  await expect(model).toHaveValue("other-model");
  await expect(
    page.getByRole("button", { name: "モデル一覧・接続確認", exact: true }),
  ).toBeEnabled();
  await page.getByRole("combobox", { name: /接続方式/ }).selectOption("openai");
  await expect(model).toHaveValue("");
  await page.getByRole("combobox", { name: /接続方式/ }).selectOption("ollama");
  await expect(model).toHaveValue("qwen3-vl:8b");
});

test("workbench applies official names, runs agents, saves issue state and reopens a case", async ({
  page,
}) => {
  await upload(page, "検査ワークベンチ");
  await expect(
    page.getByRole("heading", { name: "検査ワークベンチ", exact: true }),
  ).toBeVisible();
  await page.getByText("初回設定・vLLM接続・担当設定", { exact: true }).click(); // close/open explicitly below
  const settings = page.locator("details").filter({
    has: page.locator(":scope > summary", {
      hasText: "初回設定・vLLM接続・担当設定",
    }),
  });
  if (!(await settings.getAttribute("open")))
    await settings.locator(":scope > summary").click();
  await expect(page.getByLabel("配信モデル名", { exact: true })).toHaveValue(
    "Qwen/Qwen3.8-Flash-Next",
  );
  await page
    .getByLabel("vLLM接続先URL", { exact: true })
    .fill("http://127.0.0.1:8786/v1");
  await page.getByLabel("配信モデル名", { exact: true }).fill("fixture-vision");
  await page
    .getByRole("button", { name: "設定をこのPCに保存", exact: true })
    .click();
  await expect(page.getByRole("status")).toContainText("設定を保存");
  await page
    .getByRole("button", { name: "接続・文章／画像入力をテスト", exact: true })
    .click();
  await expect(page.getByRole("status")).toContainText("動作確認が成功");
  const agents = page.getByRole("group", { name: "担当する検査", exact: true });
  for (const name of ["日英対応付け", "スライド翻訳", "ノート翻訳", "表記ゆれ"])
    await agents.getByLabel(name, { exact: true }).uncheck();
  await page
    .getByText("公式表記の対応表（CSV／Excel）", { exact: true })
    .click();
  await page
    .getByLabel("公式表記の対応表ファイル", { exact: true })
    .setInputFiles({
      name: "terms.csv",
      mimeType: "text/csv",
      buffer: Buffer.from("日本語表記,正式な英語表記\n売上高,Revenue\n"),
    });
  await page
    .getByRole("button", { name: "対応表を検査に適用", exact: true })
    .click();
  await expect(
    page.getByText("適用済み: 1件 terms.csv", { exact: false }),
  ).toBeVisible();
  await page
    .getByRole("button", { name: "担当別の検査を開始", exact: true })
    .click();
  await expect(
    page.getByText("done: 全タスク完了。", { exact: false }),
  ).toBeVisible();
  await expect(page.locator(".workbench .issue-table")).toContainText(
    "Revenue",
  );
  await page
    .getByRole("button", { name: "画像を生成してページ確認", exact: true })
    .click();
  await expect(
    page.getByRole("img", { name: "JPスライド 1ページ", exact: true }),
  ).toBeVisible();
  const select = page.locator(".workbench .issue-table select").first();
  await select.selectOption("resolved");
  await expect(select).toHaveValue("resolved");
  const exported = page.waitForEvent("download");
  await page
    .getByRole("button", { name: "全件CSVを保存", exact: true })
    .click();
  expect((await exported).suggestedFilename()).toBe("review-issues.csv");
  await page.screenshot({
    path: "test-results/agent-workbench.png",
    fullPage: true,
  });
  await page.reload();
  await page
    .getByRole("button", { name: "検査ワークベンチ", exact: true })
    .click();
  await page.getByText("保存した案件・保存先", { exact: true }).click();
  await page
    .getByRole("button", { name: /demo-ja.pptx.*demo-en.pptx.*done/ })
    .last()
    .click();
  await expect(
    page.locator(".workbench .issue-table select").first(),
  ).toHaveValue("resolved");
});

test("workbench executes a page reviewer and verifier-driven recheck over OpenAI-compatible HTTP", async ({
  page,
}) => {
  await upload(page, "検査ワークベンチ");
  await page
    .getByLabel("vLLM接続先URL", { exact: true })
    .fill("http://127.0.0.1:8786/v1");
  await page.getByLabel("配信モデル名", { exact: true }).fill("fixture-vision");
  await page
    .getByLabel("この配信モデルで画像入力を使用する", { exact: true })
    .check();
  await page
    .getByRole("button", { name: "接続・文章／画像入力をテスト", exact: true })
    .click();
  await expect(page.getByRole("status")).toContainText(
    "文章・画像の動作確認が成功",
  );
  const agents = page.getByRole("group", { name: "担当する検査", exact: true });
  for (const name of ["日英対応付け", "ノート翻訳", "表記ゆれ", "公式表記"])
    await agents.getByLabel(name, { exact: true }).uncheck();
  await agents.getByLabel("スライド翻訳", { exact: true }).check();
  await page
    .getByLabel("検査ページ範囲（空欄で全ページ）", { exact: true })
    .fill("1");
  await page
    .getByRole("button", { name: "担当別の検査を開始", exact: true })
    .click();
  await expect(
    page.getByText("done: 全タスク完了。", { exact: false }),
  ).toBeVisible();
  await expect(page.locator(".workbench .issue-table")).toContainText(
    "検証済み",
  );
  const saved = page.waitForEvent("download");
  await page
    .getByRole("button", { name: "全件JSONを保存", exact: true })
    .click();
  const stream = await (await saved).createReadStream();
  const buffers: Buffer[] = [];
  for await (const chunk of stream!) buffers.push(chunk);
  const value = JSON.parse(Buffer.concat(buffers).toString("utf-8"));
  expect(value.run.tasks).toHaveLength(1);
  expect(value.run.tasks[0].history).toHaveLength(2);
  expect(value.run.tasks[0].issues[0].status).toBe("accepted");
  expect(value.run.tasks[0].issues[0].recheck_count).toBe(1);
  expect(value.run.effective_prompts.verifier).toBeTruthy();
});
