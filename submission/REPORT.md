# Báo cáo Day 25: SRE cho dịch vụ LLM

Chu Quang Linh · MSSV 2A202603809 · Bản chạy độc lập để đối chiếu thiết bị.
Máy đo: Ryzen 7 5800H, 8 lõi / 16 luồng, Windows build 26300, Python 3.11.4 x64. SLO giữ nguyên: TTFT p95 ≤ 800 ms, availability ≥ 99%, 30 ngày.

Kết quả cuối ở `results/`, starter chạy lại cùng Python ở `results/before/`, từng thay đổi ở `results/steps/`. Mọi lượt dùng seed 25; thứ tự thread và thời gian thực vẫn dao động. Frozen khớp SHA-256 gốc sau khi khôi phục LF từ Git. Đây là số đo mock local, chưa chứng nhận SLO production.

## Phần A: SLI, SLO và baseline

**A1.** Availability SLI = HTTP 200 / tổng request, tính cả quota rejection và shedding trong mẫu số. Latency SLI theo dõi tỷ lệ TTFT ≤ 800 ms trên request thành công, kèm p95 theo harness. `good_rate` = request vừa 200 vừa đạt TTFT / tổng request. SLO là mục tiêu trong cửa sổ; SLA là cam kết có hậu quả hợp đồng. TTFT phản ánh chờ token đầu, gồm queue/retry/backoff; TPOT phản ánh nhịp sinh token tiếp theo. Gộp hai số sẽ che việc token đầu nhanh nhưng phần trả lời kéo dài.

`results/baseline.json`: 137/137 thành công, good rate 1; TTFT p50/p95/p99 = 125/172/265 ms; TPOT p50/p95 = 8,55/8,58 ms, `meets_slo=true`. Span trong `results/baseline.spans.jsonl` dùng GenAI semconv v0.1.0, trạng thái Development; có model/token attributes, không cần ghi nội dung khách hàng.

**A2.** Tính lại percentile đúng quy ước harness:

```python
import json
from pathlib import Path
rs = [json.loads(s) for s in Path("results/baseline.requests.jsonl").read_text().splitlines()]
xs = sorted(r["ttft_ms"] for r in rs if r["status"] == 200 and r["ttft_ms"] is not None)
print(len(xs), xs[min(len(xs)-1, int(.95*len(xs)))])
```

137 mẫu; chỉ số 130 (từ 0) có TTFT 172 ms, khớp JSON. Nội suy percentile hoặc đưa lỗi có TTFT null vào mẫu là cách tính khác.

**A3.** Từ SLO trong `results/baseline.json`: 30 × 24 × 60 = 43.200 phút; budget = 1% × 43.200 = **432 phút tương đương**. Với 300 req/phút đều, tổng 12.960.000 request, budget lỗi **129.600 request**. Khi lưu lượng ngày/đêm khác nhau phải tính theo request; không đồng nhất phút downtime với budget thực tế.

## Phần B: Resilience dưới chaos

**B1.** Ô trong bảng là `success_rate / p95 TTFT ms / amplification`. Mỗi đường dẫn bên dưới chứa `chaos.json`, tính từ `results/`. Các bước tích lũy, trừ thử retry 429 được loại ở bản cuối; fingerprint từng bước nằm trong `meta.policy_sha256`.

| Thay đổi và thư mục | errors | outage | ratelimit |
|---|---|---|---|
| Starter `before/` | 0,7681 / 157 / 1 | 0 / null / 1 | 0,8519 / 188 / 1 |
| Retry tối đa 2 lần/model `steps/01-retry/` | 0,9130 / 157 / 1,188 | 0 / null / 2 | 0,8519 / 187 / 1 |
| Full jitter `steps/02-jitter/` | 0,9420 / 187 / 1,232 | 0 / null / 2 | 0,8519 / 204 / 1 |
| Breaker `steps/03-breaker/` | 0,9130 / 172 / 1,188 | 0 / null / 0,174 | 0,8519 / 172 / 1 |
| Fallback `steps/04-fallback/` | 1 / 171 / 1,290 | 1 / 109 / 1,174 | 0,8519 / 188 / 1,062 |
| Thử retry 429 `steps/05-wait-429/` | 1 / 157 / 1,290 | 1 / 93 / 1,174 | 0,8025 / 344 / 0,988 |
| Cuối `results/chaos.json` | 1,0000 / 157 / 1,290 | 1,0000 / 78 / 1,174 | 0,8519 / 187 / 1,062 |

Retry đơn thuần nhân đôi call vào model đang sập mà không cứu request. Breaker giảm call; fallback mới phục vụ được lúc circuit mở. Bản cuối errors có 89 call/69 request, outage 81/69, đạt ngưỡng success và amplification. Fallback share tương ứng 7,25% và 100% (`results/chaos.json`): duy trì availability bằng model nhỏ, chưa chứng minh chất lượng tương đương. Chênh lệch giữa lượt còn chịu lịch thread; bảng không chứng minh jitter luôn tăng success trong mọi lần chạy.

**B2.** Retry 408/500/502/503/504 cho mock chat không có tác dụng phụ. Không retry 400/401/403/404/422: cần sửa dữ liệu/quyền/tài nguyên; retry chỉ thêm tải. Giao dịch có tác dụng phụ cần idempotency key và xử lý trùng. Hai lần/model nghĩa là tối đa bốn call nếu cả hai model lỗi. Full jitter U(0, min(0,15; 0,025 × 2^(attempt−1))) giây. Breaker mở sau 4 lỗi liên tiếp, chờ 2 giây rồi cho một request probe; thành công đóng, lỗi mở lại. Lock và generation ngăn race/completion cũ. Gateway chỉ gọi `allow` một lần/model nên một probe request vẫn có thể retry hữu hạn.

**B3.** `retry-after` là thời gian chờ tối thiểu, ưu tiên hơn trần jitter; nếu ≥ 1 s thì một lần chờ đã vượt TTFT budget. Trong `steps/05-wait-429/chaos-ratelimit.requests.jsonl`, 3 request thành công có TTFT > 800 ms; p99 = 2.078 ms, so với 266 ms của `steps/04-fallback/chaos.json`. p95 chỉ tăng 188 → 344 ms vì đuôi chậm chưa chiếm 5% tập thành công. Success giảm 0,8519 → 0,8025: chờ đúng header không đảm bảo cứu request khi quota dùng chung và breaker cũng nhận lỗi 429. Bản cuối bỏ retry 429, giữ p95 187 ms, chấp nhận quota rejection. Fallback không tạo quota mới vì bucket provider dùng chung theo key. Production cần token-aware admission, deadline hoặc queue bất đồng bộ cho tác vụ chịu chờ.

## Phần C: Công bằng giữa tenant và load shedding

**C1.** Trung bình `total_ms` của request thành công trong `results/baseline.requests.jsonl` là 390,93 ms, gồm stream chứ không chỉ TTFT. Với 6 slot, capacity ≈ 6/0,39093 = 15,35 req/s. Chọn rate 9 req/s/tenant để phục vụ tải interactive và giới hạn spam liên tục 30 req/s; burst 16 hấp thụ burst ngắn (refill đầy khoảng 1,78 s khi không tiêu). Tổng quota có thể vượt capacity nên cần shedding chung. Bucket khởi tạo đầy, refill bằng monotonic time, cap bằng burst; refill/check/debit cùng lock.

Với một tenant bị giới hạn 9 req/s và shop gửi 5 req/s theo tải fairness, tổng dài hạn 14 req/s thấp hơn capacity 15,35, còn khoảng 1,35 req/s dự phòng; burst có thể tạm vượt mức này. Burst 16 là lựa chọn thực nghiệm, không phải bảo đảm toán học cho mọi Poisson burst: baseline cuối không có quota rejection, còn fairness đạt 0,9444. Ba tenant đồng thời dùng đủ 9 req/s vẫn tạo 27 req/s, nên quota đơn lẻ không thay thế admission toàn cục.

Cap inflight 12 tương ứng khoảng 6 đang phục vụ và một đợt chờ; xác nhận độ trễ bằng ramp thay vì chỉ suy luận. Không dùng p95 cũ làm điều kiện chặn tuyệt đối: mẫu 50 request thành công có thể không cập nhật khi mọi request bị từ chối, ngăn tự phục hồi. Inflight giảm khi công việc hoàn tất nên là tín hiệu sống.

**C2.** Nguồn: `results/before/fairness.json` → `results/fairness.json`.

| Tenant | Good rate trước → sau | p95 TTFT ms trước → sau |
|---|---|---|
| shop | 0,1111 → 0,9444 | 9.953 → 406 |
| noisy | 0,0590 → 0,3180 | 9.859 → 437 |

Cuối cùng shop đạt 34/36 request tốt, còn 2 request 503. Noisy đạt 97/305 tốt, 200 request bị quota trả 429 và 8 bị shed. Trong `results/fairness.requests.jsonl`, 10 bản ghi `reason=shed` có `total_ms` làm tròn bằng 0: đây là thời gian trong gateway, không phải RTT bằng không. Từ chối sớm giữ slot cho request có khả năng đạt SLO thay vì để tất cả chờ nhiều giây. Rejection vẫn tiêu availability budget; đạt ngưỡng fairness 90% không đồng nghĩa availability 99% dưới quá tải.

**C3.** Ba gateway có bucket độc lập có thể nhân tổng rate/burst của một tenant lên ba lần. Production cần quota chung qua Redis Lua hoặc cơ chế nguyên tử tương đương, TTL và chính sách khi Redis lỗi. Giới hạn theo input/output token, dự trữ ước lượng rồi đối soát usage. Gateway frozen tách check/increment inflight nên cap gần đúng; production cần semaphore/admission nguyên tử và ưu tiên hoặc weighted fair queue để bảo đảm mạnh hơn.

## Phần D: Capacity, đầu gối, Little's law

**D1.** Nguồn: `results/before/ramp.csv` → `results/ramp.csv`.

| Offered req/s | Goodput req/s trước → sau | p95 TTFT ms trước → sau |
|---:|---:|---:|
| 4 | 3,50 → 3,50 | 172 → 156 |
| 8 | 6,33 → 6,33 | 187 → 203 |
| 12 | 11,83 → 11,83 | 391 → 390 |
| 16 | 17,17 → 16,83 | 750 → 469 |
| 20 | 7,83 → 16,50 | 1.406 → 500 |
| 24 | 8,00 → 16,83 | 3.016 → 500 |
| 28 | 3,50 → 17,00 | 4.984 → 516 |

Hai `ramp_meta.json` đều có `first_step_below_slo_rps=16`. Harness định nghĩa mốc bằng good rate < 0,99, không chỉ p95 > 800 ms. Cuối tại 16 req/s, p95 469 ms nhưng good rate 0,9619 do shedding; mốc không dịch dù queue đã được kiểm soát. Tại 28 req/s, goodput 17/17 = 100% đỉnh, đạt ≥ 80%; good/success rate chỉ 0,5763. Open-loop không chờ request trước xong, tránh coordinated omission của tải closed-loop.

**D2.** Little L=λW: với W≈0,39093 s đo ở baseline nhẹ tải và λ=15 req/s, L≈5,86 gần 6 slot; capacity lý thuyết ≈15,35 req/s. W là xấp xỉ thời gian giữ slot có overhead/queue; không dùng riêng p95 TTFT 0,172 s làm W. Peak harness 17 req/s cao hơn ước lượng vì mỗi bậc phát tải chỉ 6 s, đếm cả request kết thúc sau mốc rồi chia cho 6. Cần cửa sổ dài và service-time riêng trước sizing production; không kết luận throughput ổn định vượt giới hạn slot.

**D3.** Giả định giữ prompt/output length, quota được tăng đủ và chia tải đều; headroom 20%. Chọn **5 provider replica**: ceil(60/(0,8 × 15,35))=5. Gateway cap 12 có bound lý tưởng 12/W≈30,70 req/s; 80% là 24,56 req/s, chọn **3 gateway replica** cho 60 req/s. Đây là sizing tải bình thường; muốn mất một replica mà vẫn giữ headroom 20% cần **6 provider và 4 gateway**. Các bound còn phụ thuộc CPU/network, phải benchmark thực tế.

Điều kiện quota là bắt buộc: nếu vẫn chỉ có ba tenant và giữ quota toàn cục 9 req/s/tenant thì tổng tối đa dài hạn là 27, không thể phục vụ 60 req/s thành công. Cần nhiều tenant hơn hoặc nâng quota theo phân bổ tải và capacity mới. Với 72 input token/request đo trong `results/baseline.requests.jsonl`, 60 req/s cần ít nhất 259.200 input token/phút tổng cộng; nếu chia đều ba tenant thì mỗi tenant cần 86.400, vượt 60.000/key/phút mặc định của một provider mock. Các upstream phải có quota tổng thực sự độc lập hoặc được tăng tương ứng. Redis quota chung, load balancing và benchmark TTFT/availability là yêu cầu production; tăng gateway đơn độc không tăng 6 decode slot của một provider.

## Phần E: Cảnh báo, runbook, postmortem

**E1.** Burn = error ratio/(1−SLO). Rule fire khi burn ở **cả hai** cửa sổ lớn hơn ngưỡng; tính tổng error/tổng request, không trung bình tỷ lệ từng phút. Budget tương đương theo lưu lượng đều = burn × long_window_min / 43.200 × 100%.

| Rule trong `results/alerts.json` | Dài/ngắn (phút) | Burn | Budget tương đương |
|---|---|---:|---:|
| page-fast | 60/5 | 14,4 | 2% trong 1 giờ |
| page-slow | 360/30 | 6 | 5% trong 6 giờ |
| ticket-chronic | 4.320/360 | 1 | 10% trong 3 ngày |

Cửa sổ dài chống nhiễu; cửa sổ ngắn xác nhận sự cố còn tiếp diễn và giúp clear sau phục hồi. Replay: fast page sau 34 phút, slow page sau 273 phút, chronic ticket sau 2.200 phút, chronic không page; blip không page; noise pages = 0 (`incidents`, `summary`). `budget_consumed` tính excess errors theo request cả tháng, trừ background; khác phép quy đổi thời gian đều khi traffic ngày/đêm khác nhau.

**E2. Runbook page-fast.**

1. **Xác nhận:** acknowledge, ghi thời điểm, xác minh burn cả hai cửa sổ; xem availability, good rate, TTFT p95/p99, amplification, fallback share theo tenant/model. Lab dùng JSON; dashboard production là đề xuất, chưa dựng trong bài.
2. **Khoanh vùng:** theo `correlation_id`, `tenant`, `status`, `reason`, `model`, `fallback`, `attempts`, `ttft_ms`, `tpot_ms`, `total_ms`, input/output tokens. Tách `tenant_rate_limit`, `shed`, `breaker_open`, provider errors. Dùng span GenAI kiểm model thực trả/HTTP status/usage, không ghi prompt hay PII.
3. **Giảm thiểu:** lỗi model/provider → xác nhận breaker và bật fallback sau khi kiểm capacity/quality; amplification tăng → hạn chế retry, giữ jitter, không retry quota trên đường tương tác; tenant chiếm tải → siết token quota tenant đó ở production; nghẽn slot → shed sớm/scale provider. Thay từng nhóm cấu hình, ghi before/after, rollback nếu goodput hoặc availability xấu hơn.
4. **Escalate:** gọi SRE lead ngay nếu fallback cũng lỗi, nhiều tenant bị ảnh hưởng hoặc burn không giảm sau một cửa sổ ngắn kể từ mitigation. Gọi owner provider/quota khi 429 kéo dài, product owner khi fallback giảm chất lượng. Liveness kiểm tiến trình sống; readiness lỗi dependency không tự động là lý do restart hàng loạt.
5. **Đóng:** cả hai cửa sổ dưới ngưỡng; short burn thấp thêm một cửa sổ ngắn, availability/TTFT phục hồi, amplification ổn định. Kiểm tenant thường, breaker probe, chuyển primary bằng canary, cập nhật budget và action item. Ticket có thể còn mở sau khi page clear.

**E3. Postmortem fast_burn — mô phỏng, tối đa một trang.**

**Tác động:** `results/alerts.json:incidents.fast_burn` có error ratio 25% trong 60 phút, bắt đầu phút 7.800; excess errors tiêu 0,0466 = **4,66% budget tháng**. Không suy diễn khách hàng/đơn hàng thật.

**Timeline:** phút 7.800 bắt đầu; phút 7.834 page (+34 phút); phút 7.860 kết thúc khoảng lỗi inject. Replay không thực hiện thao tác on-call nên chưa có thời điểm mitigation/clear thực đo.

**Nguyên nhân:** dữ kiện chắc chắn là chuỗi lỗi availability trong timeline tổng hợp. Giả thuyết RCA: một rollout làm giảm decode slot khả dụng của primary khi tải không giảm, gây hàng đợi và 503. Cần đối chiếu thời điểm rollout, slot utilization, TTFT và log status/model/attempts; nếu không tương quan thì kiểm quota hoặc lỗi mạng. Đây là giả thuyết có thể bác bỏ, không phải nguyên nhân đã được replay xác nhận và không quy lỗi cá nhân.

**Điều tốt/cải thiện:** multiwindow bắt fast/slow, không page blip và không noise. Detection delay 34 phút còn đáng kể; cần đánh giá thêm nhiều traffic pattern theo budget và chi phí page. Trace/log, owner và diễn tập failover giúp rút ngắn chẩn đoán; fallback cần kiểm cả chất lượng.

| Action đề xuất | Owner vai trò | Hạn | Hoàn tất khi |
|---|---|---|---|
| Diễn tập failover/phục hồi | SRE trực + gateway owner | D+1 | Có log chuyển model, success/amp đạt yêu cầu |
| Dashboard burn/quota/amplification | Observability owner | D+3 | Khoanh vùng tenant/model/correlation ID được |
| Quota token và admission nguyên tử | Gateway owner | D+7 | Nhiều replica không nhân quota |
| Rà chất lượng fallback/độ trễ alert | Product owner + SRE lead | D+7 | Có kết quả đánh giá và quyết định ghi lại |

## Ghi chú dùng AI / phương pháp kiểm chứng

**Công cụ:** ChatGPT (Codex). Ở bước starter, AI hỗ trợ đọc tài liệu, kiểm tra môi trường, chạy các kịch bản và lưu bằng chứng trong `results/before/`; tính lại p95 TTFT từ request log, đối chiếu baseline, success rate, amplification, fairness, goodput và cảnh báo với rubric để xác định phần chưa đạt. Đây là phạm vi hỗ trợ đo và phân tích được thể hiện trong ảnh trao đổi ban đầu. Thư mục `results/before/` sau đó được chạy lại bằng cùng phiên bản Python với bản cuối, nên số đo hiện tại có thể khác ảnh chụp ban đầu.

Ở các bước tiếp theo, theo yêu cầu tạo bản chạy độc lập để đối chiếu, AI còn triển khai `submission/policy.py`, `submission/alerts.json`, soạn và chỉnh sửa báo cáo, xử lý vấn đề xuống dòng LF/CRLF, chạy kiểm tra hook và chạy lại trên harness sạch. Vì vậy, phạm vi AI sử dụng trong phiên này không chỉ giới hạn ở bước đo starter.

**Cách kiểm chứng đã thực hiện trong phiên:** chạy harness gốc để sinh số liệu, tự tính lại percentile từ JSONL, đối chiếu từng ngưỡng rubric, xác minh fingerprint và hash frozen, chạy smoke suite và kiểm tra bằng `labkit`. Việc người học đối chiếu với bài trên thiết bị khác chưa được xác nhận trong báo cáo này; người học chịu trách nhiệm kiểm chứng và giải thích bài làm trước khi nộp.

Bản này phục vụ đối chiếu kỹ thuật độc lập. Bằng chứng là harness gốc, bảng từng hook, tính lại từ request log và fingerprint `meta`; không xác nhận kết quả thiết bị khác. Sáu kiểm tra policy bao phủ retry/jitter/header, refill/cap, debit đồng thời, probe đơn, completion cũ và phục hồi shedding. Chạy toàn bộ smoke suite trên Python 3.12.6: **3 passed, 2 failed**. Hai lỗi do test giả định starter: outage phải trả 503 nhưng fallback trả 200; alert phải page nhầm nhưng rule mới không page blip. Không tuyên bố toàn bộ suite đã pass và không sửa test để che kết quả. Kiểm tra cuối bằng `py -3.11 -m labkit`; thông báo sẵn sàng nộp không phải điểm số. Các giả định production và action item là đề xuất, chưa được triển khai.

Chạy lại policy/alerts hiện tại trên harness sạch từ Git, kết quả tại `results/recheck/`: errors/outage success đều 1, amplification 1,290/1,174; shop good rate 0,9444; goodput tại 28 req/s = 16,83/16,83 = 100% đỉnh; phân loại alert đúng và noise pages 0. Bảng A–E dẫn lượt chính tại `results/`; không trộn thời gian p95 giữa hai lượt.
