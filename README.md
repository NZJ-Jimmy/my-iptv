# my-iptv

自動整理的中文 / 粵語 IPTV 直播清單。GitHub Actions 每 6 小時從多個公開清單抓取頻道，測試每條線路是否真的能播，剔除失效連結後輸出 m3u / txt，可以直接在手機播放器訂閱。

最新統計見 [`output/report.md`](output/report.md)。

## 清單檔案

| 檔案 | 內容 |
|---|---|
| `output/all.m3u` / `all-single.m3u` / `all.txt` | 全部頻道 |
| `output/cantonese.m3u` / `.txt` | 粵語：香港、澳門、廣東、TVB、RTHK 等 |
| `output/mainland.m3u` / `.txt` | 大陸：央視、衛視、地方台 |
| `output/hk-mo.m3u` / `.txt` | 香港 + 澳門 |
| `output/tw.m3u` / `.txt` | 台灣 |
| `output/overseas.m3u` / `.txt` | 海外華語（新加坡、馬來西亞等） |

- `xxx.m3u`：每個頻道最多 3 條線路（依速度排序），同名的多條線路在 APTV 等播放器裡會合併成備用源。
- `xxx-single.m3u`：**去重版**，每個頻道只列最快的一條。給會把同名線路顯示成重複頻道的播放器（例如 TiviMate、iPlayTV）。
- `xxx.txt`：DIYP 格式（`分組,#genre#`），每個頻道最多 3 條，DIYP、OK影視、TVBox 會自動當備用線路。
- 所有 m3u 都帶台標和節目單（見下方「節目單」）。

## 節目單 (EPG)

- `output/epg.xml.gz`：Actions 每天自己產生的節目單，頻道 ID 與清單裡的頻道名稱完全一致，可以對到最多頻道。內容是過去 1 天到未來 3 天的節目，資料來自 [mytv-android/myepg](https://github.com/mytv-android/myepg)（大陸頻道）、[zzq1234567890/epg](https://github.com/zzq1234567890/epg)（港澳台：TVB、ViuTV、HOY、TVBS、中天、公視、澳門）和 epg.112114.xyz。部分小台沒有節目單。覆蓋率見 `report.md`。
- m3u 檔頭也寫了公開節目單網址（`x-tvg-url`），支援的播放器會自動載入，不用另外設定。
- 想用對應最完整的 `epg.xml.gz`，在播放器的節目單（EPG）設定裡加這個網址（token 同訂閱網址）：

  ```
  https://<TOKEN>@raw.githubusercontent.com/NZJ-Jimmy/my-iptv/main/output/epg.xml.gz
  ```

## 在手機上訂閱

這是**私有倉庫**，播放器沒辦法直接讀 `raw.githubusercontent.com` 的私有檔案。下面兩種方式擇一。

### 方式 A：Secret Gist（推薦，所有播放器都可用）

1. 到 <https://gist.github.com> 建一個 **Secret gist**，隨便放一個檔案（例如 `all.m3u`，內容寫 `#EXTM3U`），建立後網址最後一段就是 `GIST_ID`。
2. 建立 Personal Access Token（classic）：Settings → Developer settings → Tokens (classic)，只勾 `gist` 權限。
3. 在本倉庫 Settings → Secrets and variables → Actions：
   - **Secrets** 新增 `GIST_TOKEN` = 上一步的 token
   - **Variables** 新增 `GIST_ID` = gist 的 ID
4. 到 Actions 手動執行一次 “Update IPTV playlists”。之後的訂閱網址：

   ```
   https://gist.githubusercontent.com/<你的帳號>/<GIST_ID>/raw/all.m3u
   https://gist.githubusercontent.com/<你的帳號>/<GIST_ID>/raw/cantonese.m3u
   https://gist.githubusercontent.com/<你的帳號>/<GIST_ID>/raw/all.txt
   ```

   Secret gist 不會出現在搜尋結果，但知道網址的人都能讀取，不要公開分享網址。

### 方式 B：直接用 token 讀私有倉庫

建立一個 fine-grained token（只選本倉庫、Contents: Read-only），然後訂閱：

```
https://<TOKEN>@raw.githubusercontent.com/NZJ-Jimmy/my-iptv/main/output/all.m3u
```

部分播放器不支援網址裡帶帳號密碼，遇到的話請改用方式 A。

### 播放器設定

| 播放器 | 平台 | 用哪個檔案 | 設定位置 |
|---|---|---|---|
| APTV、iPlayTV | iOS / Apple TV | `.m3u` | 新增播放清單 → 貼上網址，開啟自動更新 |
| TiviMate | Android / 電視盒 | `.m3u` | Add playlist → M3U playlist → Enter URL |
| OK影視、TVBox | Android / 電視盒 | `.txt` 或 `.m3u` | 設定 → 直播 → 填網址 |
| DIYP 影音 | Android | `.txt` | 設定 → 自定義數據源 |

## 自訂

全部設定都在 `config/`，改完 push 後 Actions 會自動重新產生清單。

- `config/sources.yaml`：上游來源，新增或停用來源都在這裡。
- `config/channels.yaml`：名稱統一規則（例如 `CCTV-1 綜合` → `CCTV1`）、分組規則、粵語判定、輸出檔案、測活參數（逾時、並發、每頻道保留幾條）。
- `config/blocklist.txt`：不要的頻道名稱或網址關鍵字。

## 運作方式

```
sources.yaml ─► 抓取 (scripts/fetch.py)
              ─► 篩選中文頻道、統一名稱、分組、合併同名頻道 (scripts/normalize.py)
              ─► 並發測活 (scripts/check.py)
              ─► 輸出 m3u / txt / report.md (scripts/export.py)
```

- **測活**：m3u8 會一路抓到第一個影片分片，確認真的有內容；回傳 HTML 錯誤頁、404 或逾時的都算失效。
- **容錯**：曾經可用的線路要連續失敗 2 次才剔除（記錄在 `state/health.json`），避免一次網路抖動就被誤刪。
- **地區限制**：GitHub Actions 主機在美國，只限大陸 IP 的線路在這裡會被判定失效。如果某個來源你確定能在自己的網路播，可以在 `sources.yaml` 把該來源設成 `check: false`，跳過測活直接保留。

## 本地執行

```bash
pip install -r requirements.txt
python -m pytest -q
python scripts/main.py --no-check   # 不測活，快速確認解析與輸出
python scripts/main.py              # 完整流程
```

## 來源

清單整理自 [iptv-org/iptv](https://github.com/iptv-org/iptv)、[Free-TV/IPTV](https://github.com/Free-TV/IPTV)，以及多個社群維護的中文直播清單（完整列表見 `config/sources.yaml`）。本倉庫只收集公開網路上的連結，不儲存或轉發任何影音內容。
