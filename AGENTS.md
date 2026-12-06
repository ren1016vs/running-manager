# Running Manager — エージェント運用ルール

## 目的
天草パールラインマラソン（2027年3月13日・ハーフ・目標 5'30"/km ＝ ハーフ約1時間56分）に向けたトレーニング管理と可視化ダッシュボードの運用。

## データソースと取得ルール
- **入力正本**：Google ドライブ `Gemini_Inbox`（フォルダ ID: `17zd7hcADdAmYPMyZkLOu3e3wFPmTRA5c`）
- **対象ファイル**：`ヘルスケアまとめ（Gemini連携用）.md`（Muse が Apple Health から自動作成）
- Muse は同名ファイルを新規作成する場合があるため、必ず `gdrive readonly search --parent-id 17zd7hcADdAmYPMyZkLOu3e3wFPmTRA5c --name-contains "ヘルスケアまとめ" --json` で `modifiedTime` が最新のファイル ID を自動選択して取得すること。
- **Google ドライブ上の元ファイルは絶対に編集・削除しない**（Gemini セッションとの共通入力正本を維持するため）。

## 更新手順
```bash
cd /Users/sakaguchiren/projects/running-manager
python3 scripts/sync_and_build.py
git status
git add docs/ plans/
git commit -m "chore: ランニングデータ更新"
git push
```

## プライバシー・セキュリティ方針
- `data/`（`latest.md`・`history.json`・`snapshots/`）は `.gitignore` により除外されており、**絶対に Git にコミットしない**。
- 公開対象となる `docs/`・`plans/` には本名（「坂口」「坂口廉」）を出力せず、`config.json` の `athlete_name`（`REN`）を使用する。
