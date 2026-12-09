# Running Manager（REN）

天草パールラインマラソン（2027年3月13日・ハーフ・目標 5'30"/km）向けの個人ランニング管理リポジトリ。  
Google ドライブ `Gemini_Inbox` に出力される Muse の Apple Health データを自動取得・蓄積し、スマホのホーム画面からアプリのように見られる HTML ダッシュボード（`docs/index.html`）とロードマップ（`plans/roadmap.md`）を生成します。

## 全体構成

```mermaid
flowchart LR
  A["iPhone / Apple Watch<br/>(Muse 自動出力)"] --> B["Google Drive<br/>Gemini_Inbox"]
  B -->|"gemini セッション"| C["Gemini コーチ"]
  B -->|"gdrive readonly"| D["scripts/sync_and_build.py"]
  D --> E["data/history.json<br/>(ローカル蓄積・Git除外)"]
  D --> F["docs/index.html<br/>(SVGグラフ・図解)"]
  D --> G["plans/roadmap.md<br/>(Mermaid図解)"]
  F --> H["GitHub Pages / Cloudflare Pages<br/>(iPhone ホーム画面)"]
```

## 日々の更新方法

WorkOutDoors から詳細なラップ・心拍ドリフトを取り込む場合は、iPhone 版 WorkOutDoors の `Workouts` → 共有 → `Export GPX` で Google ドライブの `Gemini_Inbox` へ保存してから以下を実行します（GPX 生ファイルは `data/gpx/` に保存され、Git には含まれません）。

```bash
cd /Users/sakaguchiren/projects/running-manager
python3 scripts/sync_and_build.py
git add docs/ plans/
git commit -m "chore: ランニングデータ更新"
git push
```

## スマホから見るための公開手順

### パターンA：GitHub Pages（Public・最速）
1. GitHub で新規リポジトリ `running-manager` を作成（README などは追加しない）。
2. ローカルから初回 push：
   ```bash
   cd /Users/sakaguchiren/projects/running-manager
   git remote add origin git@github.com:ren1016vs/running-manager.git
   git push -u origin main
   ```
3. GitHub の **Settings → Pages → Build and deployment** で、Source を `Deploy from a branch`、Branch を `main` / `/docs` に設定して保存。

### パターンB：Cloudflare Pages（Private リポのまま運用）
1. GitHub で **Private** リポジトリ `running-manager` を作成して同様に push。
2. Cloudflare Pages で対象リポジトリを接続し、Build command は空欄、Build output directory に `docs` を指定してデプロイ。

## iPhone のホーム画面に置く手順
1. 公開された URL を iPhone の **Safari** で開く。
2. 下部の **共有ボタン（□↑）** をタップ。
3. **「ホーム画面に追加」** を選択（名前は `RUN管理` など）。
以降、ホーム画面のアイコンからワンタップでグラフ・進捗を確認できます。
