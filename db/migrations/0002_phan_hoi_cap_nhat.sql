-- Mỗi phiên chỉ có một phản hồi cho mỗi câu hỏi (và cho mỗi điều, với phản hồi "trích dẫn này không
-- đúng"): gửi lại thì cập nhật bản cũ. Phản hồi chép từ logs.db cũ không có phiên nên không bị ràng buộc.

ALTER TABLE phan_hoi ADD COLUMN cap_nhat_luc timestamptz;

CREATE UNIQUE INDEX phan_hoi_moi_phien ON phan_hoi (cau_hoi_id, phien_id, coalesce(dieu_id, ''))
  WHERE cau_hoi_id IS NOT NULL AND phien_id IS NOT NULL;
