# Bộ câu so sánh (bảng)

10 câu tự viết bằng mô hình ngôn ngữ, mỗi câu so sánh hoặc liệt kê từ 3 mục trở lên theo cùng tiêu
chí, nên câu trả lời tốt nên có bảng (`"can_bang": true`). Chưa có người kiểm lại.

Để riêng khỏi `eval/datasets/` để không đổi mẫu 60 câu của eval-quick (mẫu chia theo tỷ lệ nhóm),
nhờ vậy vẫn so được với baseline. Chưa có điều vàng: bộ này chỉ đo hành vi (có bảng hay không), không
đo truy xuất.

    uv run python -m eval.run_eval --che-do agent --dataset eval/bang/bang_v1.jsonl --ten bang

Chỉ số trong báo cáo: `co_bang` (tỷ lệ câu cần bảng có bảng) và `bang_thua` (tỷ lệ câu không cần mà
vẫn có bảng, đo trên eval-quick).

## Kết quả (2/12/2026, Gemini 3.5 Flash-Lite, prompt he_thong_v3)

- Bộ này: 5/10 câu có bảng (`eval/reports/2026-12-02-2b1692b-agent.json`). Các câu có bảng là câu
  nhiều mục và nhiều thuộc tính (thời hạn báo trước theo loại hợp đồng, thời gian thử việc, nghỉ việc
  riêng, thời hiệu, loại hình doanh nghiệp). Các câu không có bảng chủ yếu là danh sách một thuộc
  tính (hình phạt chính, hàng thừa kế, hình thức kỷ luật), trả lời bằng gạch đầu dòng là hợp lý; b0008
  chỉ có 2 nhóm tuổi nên gắn `can_bang` là chưa đúng.
- 60 câu eval-quick: 1/60 câu có bảng khi không cần (`bang_thua` 0,02).
