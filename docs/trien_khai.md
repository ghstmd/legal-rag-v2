# Triển khai công khai bằng Tailscale Funnel

Bản công khai chạy trên một máy ở nhà, chỉ bật khi demo hoặc phỏng vấn, chi phí 0 đ:

- Docker Compose chạy app, Postgres (dữ liệu người dùng) và Ollama chỉ dùng CPU (vector câu hỏi
  `bge-m3`).
- Tailscale Funnel đưa app ra Internet ở một URL cố định `https://<máy>.<tailnet>.ts.net`. Không
  cần VPS, tên miền hay mở cổng router.
- Bước nặng (dựng `legal.db`, embed, eval) vẫn làm trên laptop. Máy chủ chỉ nhận file
  `data/legal.db` đã dựng sẵn.

```
Internet ──https──▶ Tailscale Funnel (:443) ──▶ 127.0.0.1:8000 ──▶ container app (172.30.77.0/24)
                                                                    ├─ postgres (volume pgdata)
                                                                    └─ ollama-cpu (bge-m3)
```

## 1. Cài đặt (một lần)

| | Linux (Mint, Ubuntu) | Windows |
|---|---|---|
| Docker | [Docker Engine](https://docs.docker.com/engine/install/) và plugin compose; thêm mình vào nhóm `docker` | [Docker Desktop](https://docs.docker.com/desktop/setup/install/windows-install/) với WSL2 |
| Tailscale | `curl -fsSL https://tailscale.com/install.sh \| sh` rồi `sudo tailscale up` | [Trình cài đặt](https://tailscale.com/download/windows), đăng nhập |
| Git | `sudo apt install git make` | [Git for Windows](https://git-scm.com/download/win) (không cần make, xem lệnh PowerShell bên dưới) |

Các lệnh `sudo` cần một terminal thật để nhập mật khẩu. Trên Linux, cho phép người dùng thường điều
khiển Tailscale để `make funnel` không cần `sudo`:

```bash
sudo tailscale set --operator=$USER
```

Bật HTTPS và Funnel cho tailnet: lần đầu chạy `tailscale funnel`, lệnh in ra một đường dẫn
`https://login.tailscale.com/f/funnel?...`. Mở đường dẫn đó, đồng ý bật HTTPS và Funnel cho máy
này. Có thể kiểm lại trong trang quản trị Tailscale: DNS → HTTPS Certificates, và Access controls
có `nodeAttrs` với `funnel`.

## 2. Mã nguồn, dữ liệu, `.env`

```bash
git clone https://github.com/ghstmd/legal-rag-v2.git && cd legal-rag-v2
```

Chép `data/legal.db` (khoảng 1 GB, đã chạy `make build` và `make embed`) từ laptop sang máy chủ.
Cách gọn nhất là Taildrop qua Tailscale:

```bash
# trên laptop
tailscale file cp data/legal.db <tên-máy-chủ>:
# trên máy chủ Linux (Windows: file nằm trong thư mục Downloads, chuyển vào data\)
mkdir -p data && sudo tailscale file get data/
```

Tạo `.env` từ `.env.example`:

| Biến | Giá trị |
|---|---|
| `GEMINI_API_KEY` | Một khóa duy nhất, gói miễn phí |
| `PG_PASSWORD` | Mật khẩu ngẫu nhiên, ví dụ `openssl rand -hex 16` |
| `ADMIN_USER`, `ADMIN_PASS` | Đăng nhập `/quan-tri` |
| `TURNSTILE_SITE_KEY`, `TURNSTILE_SECRET` | Tùy chọn. Tạo widget ở trang Cloudflare Turnstile với hostname `<máy>.<tailnet>.ts.net` |

Không cần `USER_DB_URL`: trong compose, app tự nối tới service `postgres`.

## 3. Chạy

Linux:

```bash
make public        # build và chạy app + postgres + ollama-cpu, tải bge-m3, in /health
make funnel        # Funnel cổng 443 → app ở cổng 8000, in URL công khai
```

Máy có GPU NVIDIA thì dùng `make public OLLAMA_PROFILE=ollama`, với điều kiện Docker đã có
[NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)
(`docker info` có runtime `nvidia`). Không có thì để mặc định `ollama-cpu`: Ollama chỉ tính vector
cho câu hỏi nên CPU là đủ.

Windows (PowerShell, trong thư mục repo):

```powershell
$env:CONFIG = "config.public.toml"
docker compose --profile ollama-cpu up -d --build --wait
docker compose exec ollama-cpu ollama pull bge-m3
tailscale funnel --bg 8000
tailscale funnel status
```

Container app tự áp dụng migration Postgres khi khởi động (`docker/entrypoint.sh`), nên không cần
`make migrate`. Lệnh này chỉ dùng khi chạy app ngoài Docker.

## 4. Kiểm tra

Trên máy chủ:

- `curl -s localhost:8000/health`: `cong_khai: true`, `luu_nguoi_dung: postgres`,
  `llm_san_sang: true`, `xep_lai_theo_nghia` là `ok` (hoặc `chua_dung` trước câu hỏi đầu).
- Mở `http://localhost:8000/quan-tri`. Dòng đầu trang phải báo kết nối tới từ `172.30.77.1` và nằm
  trong `proxy_tin_cay`.
  - Nếu báo địa chỉ khác (có thể gặp với Docker Desktop trên Windows), thêm địa chỉ đó vào
    `[public] proxy_tin_cay` trong `config.public.toml`, rồi `docker compose up -d`.
  - Nếu không sửa, mọi người dùng bị đếm chung một IP (3 câu mỗi phút cho cả Internet).

Từ mạng ngoài, ví dụ điện thoại tắt Wi-Fi, dùng 4G, không bật Tailscale:

- [ ] `https://<máy>.<tailnet>.ts.net/health` trả JSON.
- [ ] Mở trang, thấy hộp thông báo quyền riêng tư.
- [ ] Hỏi một câu: các bước tra cứu hiện dần, rồi tới câu trả lời.
  - Nếu đường truyền đệm SSE, giao diện tự chuyển sang chế độ JSON (`/api/chat?stream=0`) từ câu
    sau. Câu đang hỏi vẫn nhận đủ khi xong, chỉ không hiện dần.
- [ ] Bấm 👎, chọn lý do, gửi được.
- [ ] `https://<máy>.<tailnet>.ts.net/quan-tri` trả 404.
- [ ] Hỏi 4 câu liền trong một phút: câu thứ 4 báo "hỏi hơi nhanh".

Trang quản trị chỉ mở được:
- trên máy chủ: `http://localhost:8000/quan-tri`;
- hoặc từ thiết bị đang bật Tailscale trong cùng tailnet: `https://<máy>.<tailnet>.ts.net/quan-tri`.
  Kết nối này đi thẳng trong tailnet, không qua Funnel, nên không mang header Funnel.

## 5. Tắt, cập nhật, sao lưu

```bash
make funnel-tat                # đóng Funnel; app vẫn chạy trên máy
docker compose down            # dừng container; dữ liệu Postgres giữ trong volume pgdata
git pull && make public        # cập nhật mã nguồn rồi chạy lại
docker compose restart app     # sau khi thay data/legal.db mới
docker compose exec postgres pg_dump -U legal legal_rag > sao_luu.sql   # sao lưu dữ liệu người dùng
```

`docker compose down -v` xóa luôn volume, tức là mất toàn bộ câu hỏi và phản hồi. Chỉ dùng khi chắc
chắn.

Câu hỏi quá 90 ngày được xóa lúc app khởi động và mỗi 6 giờ. Người dùng xin xóa qua issue GitHub:
tìm câu đó ở `/quan-tri/tim` rồi bấm Xóa.

## Sự cố thường gặp

| Hiện tượng | Nguyên nhân, cách xử lý |
|---|---|
| `make public` báo `đặt PG_PASSWORD trong .env` | Thiếu `PG_PASSWORD` |
| App không lên, log báo `failed to resolve host 'postgres'` | Container Postgres tạo từ trước khi mạng compose được tạo lại, nên mất tên `postgres` trong mạng mới: `docker compose up -d --force-recreate --no-deps postgres` rồi `make public`. Dữ liệu trong volume `pgdata` không mất |
| Báo network `legal-rag-v2_default` cần tạo lại | Mạng compose cũ (trước khi có subnet cố định): `docker compose down` rồi chạy lại. Dữ liệu trong volume không mất |
| Subnet `172.30.77.0/24` trùng mạng khác | Đổi subnet và gateway trong `docker-compose.yml`, đổi theo trong `proxy_tin_cay` |
| Mọi người dùng bị "hỏi hơi nhanh" cùng lúc | Gateway không nằm trong `proxy_tin_cay`: xem dòng đầu `/quan-tri` |
| `sh: set: Illegal option -` khi container khởi động (Windows) | `docker/entrypoint.sh` bị đổi sang CRLF. Repo có `.gitattributes` giữ LF; clone lại, hoặc `git checkout -- docker/entrypoint.sh` |
| `xep_lai_theo_nghia: loi` | Ollama chưa chạy hoặc chưa có `bge-m3`: `docker compose exec ollama-cpu ollama pull bge-m3`. App vẫn trả lời bằng FTS |
| `xep_lai_theo_nghia: tat` | `legal.db` không có bảng `vec_dieu`: chạy `make embed` trên laptop rồi chép lại |
| Hết lượt trước 15:00 | Gói miễn phí Gemini hết lượt trong ngày; app ngừng nhận câu khi còn dưới `du_tru` lượt |
| Máy ngủ giữa buổi demo | Tắt chế độ ngủ trong lúc demo |
