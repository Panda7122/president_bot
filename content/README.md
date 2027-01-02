# 自訂遊戲內容

每種內容各有一個清單檔案，也可以在裡面改價格和機率。

清單不會存進 git，git 裡只有範例 `*.example.toml`。要自訂時，把範例複製成同名的檔案再修改，例如：

```bash
cp shop.example.toml shop.toml
```

沒有自己的版本時，機器人會直接使用範例。更新專案後，範例可能有新的內容或欄位，需要的話再自己搬過去。

| 檔案 | 內容 | 圖片資料夾 |
| --- | --- | --- |
| `cards.toml` | 抽卡價格、稀有度與卡牌 | `images/cards/` |
| `pets.toml` | 寵物、牠們的需求與食物 | `images/pets/` |
| `equipment.toml` | 寵物設備 | 無 |
| `estate.toml` | 房地產與公共場所 | `images/estate/` |
| `vet.toml` | 疾病與治療 | 無 |
| `columbarium.toml` | 靈骨塔的塔位 | 無 |
| `fish.toml` | 魚 | `images/fish/` |
| `animals.toml` | 打獵地區與獵物 | `images/animals/` |
| `jobs.toml` | 工作與它訓練的能力 | 無 |
| `monsters.toml` | 怪物 | `images/monsters/` |
| `hunters.toml` | 打怪的職業與技能 | 無 |
| `shop.toml` | 商品與身份組 | `images/shop/` |
| `stocks.toml` | 聊天股與賭場股，以及它們的參數 | 無 |
| `dnd_classes.toml` | DND 的種族與職業 | 無 |
| `dnd_monsters.toml` | DND 的怪物與首領 | `images/dnd/` |
| `dnd_dungeons.toml` | DND 的地下城與事件 | 無 |

圖片支援 PNG、JPG、WebP 與 GIF，每張不要超過 8 MB。

## 新增內容

以卡牌為例：

1. 把圖片放到 `images/cards/`，建議使用直式 3:4，例如 600×800。其他比例在十連抽的圖片中會被裁切。
2. 在 `cards.toml` 加上一段：

   ```toml
   [[cards]]
   id = "my_card"
   name = "我的卡牌"
   rarity = "SR"
   emoji = "🎴"
   text = "卡牌說明"
   image = "cards/my_card.png"
   ```

3. 重新啟動機器人。清單寫錯時，機器人會停止啟動並說明哪裡有問題；圖片不存在時只會警告，仍可正常使用。

新增房地產時填入 `lat`、`lon`（緯度與經度），就會使用當地的即時天氣。在 Google 地圖按右鍵可以查到座標。

怪物的圖片建議橫式 16:9，商品的圖片建議正方形。魚的圖片請用透明背景、頭朝左，水族箱會自動翻轉。

## 在商店販賣身份組

1. 在 Discord 伺服器設定建立身份組，不要給它管理權限。
2. 確認機器人有「管理身份組」權限，並把機器人的身份組拖到要販賣的身份組**上面**。
3. 在 `shop.toml` 找到身份組範例，拿掉每行開頭的 `#`，把 `role` 改成身份組的名稱，也可以填 ID。
4. 重新啟動機器人。

## 刪除內容

從清單刪除的卡牌、魚、獵物或道具不會再出現，也不會顯示在圖鑑、背包和水族箱。成員擁有的紀錄會保留，把同樣的 `id` 加回來就會恢復。

內附的圖片使用 Noto Color Emoji（Apache License 2.0）與 Noto Sans CJK（SIL Open Font License 1.1）製作。
