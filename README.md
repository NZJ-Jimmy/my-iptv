# my-iptv

自動整理的中文 / 粵語 IPTV 直播清單。GitHub Actions 每 6 小時從多個公開清單抓取頻道，測試每條線路是否真的能播，剔除失效連結後輸出 m3u / txt，可以直接在手機播放器訂閱。

清單放在 [Release](https://github.com/NZJ-Jimmy/my-iptv/releases/tag/latest) 裡，每次更新直接覆蓋，不會在倉庫裡產生提交。最新統計見 Release 說明。

## 清單檔案

| 檔案 | 內容 |
|---|---|
| `all.m3u` / `all-single.m3u` / `all.txt` | 全部頻道 |
| `cantonese.m3u` / `.txt` | 粵語：香港、澳門、廣東、TVB、RTHK 等 |
| `mainland.m3u` / `.txt` | 大陸：央視、衛視、地方台 |
| `hk-mo.m3u` / `.txt` | 香港 + 澳門 |
| `tw.m3u` / `.txt` | 台灣 |
| `overseas.m3u` / `.txt` | 海外華語（新加坡、馬來西亞等） |

- `xxx.m3u`：每個頻道最多 3 條線路（**最清晰的在前，同樣清晰度再比速度**），同名的多條線路在 APTV 等播放器裡會合併成備用源。
- `xxx-single.m3u`：**去重版**，每個頻道只列**最高清且最快**的一條。給會把同名線路顯示成重複頻道的播放器（例如 TiviMate、iPlayTV）。
- `xxx.txt`：DIYP 格式（`分組,#genre#`），每個頻道最多 3 條，DIYP、OK影視、TVBox 會自動當備用線路。
- 所有 m3u 都帶台標和節目單（見下方「節目單」）。

## 節目單 (EPG)

- `epg.xml.gz`：Actions 每天自己產生的節目單，頻道 ID 與清單裡的頻道名稱完全一致，可以對到最多頻道。內容是過去 1 天到未來 3 天的節目，資料來自 [mytv-android/myepg](https://github.com/mytv-android/myepg)（大陸頻道）、[zzq1234567890/epg](https://github.com/zzq1234567890/epg)（港澳台：TVB、ViuTV、HOY、TVBS、中天、公視、澳門）和 epg.112114.xyz。部分小台沒有節目單。覆蓋率見 Release 說明。
- m3u 檔頭也寫了公開節目單網址（`x-tvg-url`），支援的播放器會自動載入，不用另外設定。
- 想用對應最完整的 `epg.xml.gz`，在播放器的節目單（EPG）設定裡加這個網址：

  ```
  https://github.com/NZJ-Jimmy/my-iptv/releases/download/latest/epg.xml.gz
  ```

## 在手機上訂閱

倉庫需為**公開**（Release 檔案才能免驗證下載）。訂閱網址格式：

```
https://github.com/NZJ-Jimmy/my-iptv/releases/download/latest/<檔名>
```

常用：

```
https://github.com/NZJ-Jimmy/my-iptv/releases/download/latest/all.m3u
https://github.com/NZJ-Jimmy/my-iptv/releases/download/latest/all-single.m3u
https://github.com/NZJ-Jimmy/my-iptv/releases/download/latest/cantonese.m3u
https://github.com/NZJ-Jimmy/my-iptv/releases/download/latest/all.txt
```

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
- `config/aliases.txt`：頻道別名表，一行一個頻道：`統一名稱,別名1,別名2`。看到同一個頻道被拆成兩個（例如 `Anhui TV` 和 `安徽卫视`），加一行就會合併。
- `config/blocklist.txt`：不要的頻道名稱或網址關鍵字。

## 運作方式

```
sources.yaml ─► 抓取 (scripts/fetch.py)
              ─► 篩選中文頻道、統一名稱、分組、合併同名頻道 (scripts/normalize.py)
              ─► 並發測活 (scripts/check.py)
              ─► 輸出 m3u / txt / report.md (scripts/export.py)
```

- **測活**：m3u8 會一路抓到第一個影片分片（有多種畫質時選最高的那個子清單），下載一小段確認真的有內容；回傳 HTML 錯誤頁、404 或逾時的都算失效。
- **解析度**：用 ffprobe 分析下載到的那段分片，取得實際解析度與幀率，不只看來源標的「高清」字樣。沒裝 ffprobe 時改看 m3u8 宣告的 `RESOLUTION`。`channels.yaml` 的 `min_height` 可設軟性門檻（例如 720：頻道有 720p 以上的線路時，就不保留更模糊的備用線路）。
- **佔位畫面過濾**：剔除「頻道已失效 / 無訊號」之類的假線路，包括：很短的點播清單（帶 `#EXT-X-ENDLIST`、總長不到 10 分鐘）、單一 mp4 檔，以及同一段影片被當成 3 個以上不同頻道的來源（真正的直播在同一時間不會下載到一模一樣的內容）。這些線路也不適用下面「連續失敗 2 次才剔除」的寬限。
- **名稱合併**：除了 `aliases.txt` 和 `channels.yaml` 的規則，地方台的「X」「X综合」「X电视台」「X新闻综合 / X新闻」也會自動視為同一個頻道。
- **容錯**：曾經可用的線路要連續失敗 2 次才剔除（記錄在 Release 的 `health.json`），避免一次網路抖動就被誤刪。
- **地區限制**：GitHub Actions 主機在美國，只限大陸 IP 的線路在這裡會被判定失效。如果某個來源你確定能在自己的網路播，可以在 `sources.yaml` 把該來源設成 `check: false`，跳過測活直接保留。

## 本地執行

需要 Python 3.10+；建議裝 ffmpeg（提供 ffprobe）才能量測解析度，例如 `sudo apt install ffmpeg` 或 `brew install ffmpeg`。

```bash
pip install -r requirements.txt
python -m pytest -q
python scripts/main.py --no-check   # 不測活，快速確認解析與輸出
python scripts/main.py              # 完整流程
```

## 來源

清單整理自 [iptv-org/iptv](https://github.com/iptv-org/iptv)、[Free-TV/IPTV](https://github.com/Free-TV/IPTV)，以及多個社群維護的中文直播清單（完整列表見 `config/sources.yaml`）。本倉庫只收集公開網路上的連結，不儲存或轉發任何影音內容。
