# Running Manager — エージェント運用ルール

## 目的
天草パールラインマラソン（2027年3月13日・ハーフ・目標 5'30"/km ＝ ハーフ約1時間56分）に向けたトレーニング管理と可視化ダッシュボードの運用。

## データソースと取得ルール
- **実績データ（Muse / Apple Health）**：Google ドライブ `Gemini_Inbox`（フォルダ ID: `17zd7hcADdAmYPMyZkLOu3e3wFPmTRA5c`）内の最新 `ヘルスケアまとめ（Gemini連携用）.md`。
  - Muse は同名ファイルを新規作成する場合があるため、必ず `gdrive readonly search --parent-id 17zd7hcADdAmYPMyZkLOu3e3wFPmTRA5c --name-contains "ヘルスケアまとめ" --json` で `modifiedTime` が最新のファイル ID を自動選択する。
  - **Google ドライブ上の元ファイルは絶対に編集・削除しない**。
- **詳細ラップデータ（WorkOutDoors GPX）**：Google ドライブ `Gemini_Inbox` に保存された `.gpx` ファイルを `scripts/analyze_gpx.py` が自動取得し、`data/gpx/` に保存して 1km ラップ・心拍ドリフトを解析する（生の緯度経度は `docs/` へ出さない）。
- **トレーニング計画（唯一の正）**：[`plan/schedule_2027.json`](plan/schedule_2027.json)
  - Google カレンダー上の予定のうち、タイトルが **`【ラン】`** または **`【本番】`** で始まるイベントのみを厳密に抽出して同期する。
  - 歯科・飲み会などのプライベート予定は絶対に取り込まない・公開しない。

## 更新手順
```bash
cd /Users/sakaguchiren/projects/running-manager
python3 scripts/sync_calendar.py --pull   # カレンダーから最新メニューを取得
python3 scripts/sync_and_build.py         # Muse実績取得 + ダッシュボード再生成
git status
git add docs/ plans/ plan/
git commit -m "chore: ランニングデータ・メニュー更新"
git push
```

## プライバシー・セキュリティ方針
- `data/`（`latest.md`・`history.json`・`snapshots/`）は `.gitignore` により除外されており、**絶対に Git にコミットしない**。
- 公開対象となる `docs/`・`plans/`・`plan/` には本名（「坂口」「坂口廉」）およびプライベート予定を含めない。
