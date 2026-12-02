# Bộ câu so sánh (bảng)

10 câu tự viết bằng mô hình ngôn ngữ, mỗi câu so sánh hoặc liệt kê từ 3 mục trở lên theo cùng tiêu
chí, nên câu trả lời tốt nên có bảng (`"can_bang": true`). Chưa có người kiểm lại.

Để riêng khỏi `eval/datasets/` để không đổi mẫu 60 câu của eval-quick (mẫu chia theo tỷ lệ nhóm),
nhờ vậy vẫn so được với baseline. Chưa có điều vàng: bộ này chỉ đo hành vi (có bảng hay không), không
đo truy xuất.

    uv run python -m eval.run_eval --che-do agent --dataset eval/bang/bang_v1.jsonl --ten bang

Chỉ số trong báo cáo: `co_bang` (tỷ lệ câu cần bảng có bảng) và `bang_thua` (tỷ lệ câu không cần mà
vẫn có bảng, đo trên eval-quick).
