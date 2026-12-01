-- Dữ liệu do người dùng tạo ra: phiên, câu hỏi, các bước tool, phản hồi.
-- Không chứa dữ liệu pháp luật (nằm trong data/legal.db).

CREATE TABLE phien (
  id       uuid PRIMARY KEY,           -- mã phiên ngẫu nhiên của tab trình duyệt
  tao_luc  timestamptz NOT NULL,
  ip_bam   text                        -- IP băm với muối đổi mỗi ngày, không lưu IP thô
);
CREATE INDEX phien_tao_luc ON phien (tao_luc);

CREATE TABLE cau_hoi (
  id          bigserial PRIMARY KEY,
  phien_id    uuid REFERENCES phien (id) ON DELETE SET NULL,
  tao_luc     timestamptz NOT NULL,
  noi_dung    text,                    -- NULL khi quá hạn lưu nhưng được giữ vì đã đưa vào eval
  tra_loi     jsonb,
  model       text,
  prompt      text,                    -- phiên bản prompt
  so_lan_goi  integer,
  token_vao   integer,
  token_ra    integer,
  ms          integer,
  loi         text
);
CREATE INDEX cau_hoi_tao_luc ON cau_hoi (tao_luc);
CREATE INDEX cau_hoi_phien ON cau_hoi (phien_id);

CREATE TABLE buoc (
  cau_hoi_id       bigint NOT NULL REFERENCES cau_hoi (id) ON DELETE CASCADE,
  n                integer NOT NULL,
  tool             text NOT NULL,
  tham_so          jsonb,
  ket_qua_tom_tat  text,               -- tóm tắt kết quả, không lưu toàn bộ
  ms               integer,
  PRIMARY KEY (cau_hoi_id, n)
);

CREATE TABLE phan_hoi (
  id          bigserial PRIMARY KEY,
  cau_hoi_id  bigint REFERENCES cau_hoi (id) ON DELETE CASCADE,
  phien_id    uuid REFERENCES phien (id) ON DELETE SET NULL,
  tao_luc     timestamptz NOT NULL,
  dung        boolean NOT NULL,
  ly_do       text[] NOT NULL DEFAULT '{}' CHECK (
    ly_do <@ ARRAY['trich_dan_sai', 'thieu_can_cu', 'sai_noi_dung', 'loi_thoi',
                   'khong_hieu_cau_hoi', 'khac']::text[]
  ),
  dieu_id     text,
  ghi_chu     text CHECK (char_length(ghi_chu) <= 2000),
  trang_thai  text NOT NULL DEFAULT 'moi' CHECK (
    trang_thai IN ('moi', 'da_xem', 'dua_vao_eval', 'bo_qua')
  )
);
CREATE INDEX phan_hoi_tao_luc ON phan_hoi (tao_luc);
CREATE INDEX phan_hoi_trang_thai ON phan_hoi (trang_thai);
CREATE INDEX phan_hoi_cau_hoi ON phan_hoi (cau_hoi_id);
