# 自訂遊戲內容

- `catalog.toml`：卡牌、稀有度、寵物、食物、魚、獵物與工作的清單，也可以改價格和機率。
- `images/`：圖片。支援 PNG、JPG、WebP 與 GIF，每張不要超過 8 MB。

新增一張卡牌：

1. 把圖片放到 `images/cards/`，建議使用直式 3:4，例如 600×800。其他比例在十連抽的圖片中會被裁切。
2. 在 `catalog.toml` 加上一段：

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

魚的圖片請用透明背景、頭朝左，水族箱會自動翻轉。

從清單刪除的卡牌、魚或獵物不會再出現，也不會顯示在圖鑑、背包和水族箱。成員擁有的紀錄會保留，把同樣的 `id` 加回來就會恢復。

內附的圖片使用 Noto Color Emoji（Apache License 2.0）與 Noto Sans CJK（SIL Open Font License 1.1）製作。
