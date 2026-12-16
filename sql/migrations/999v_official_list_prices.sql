-- 12/16 대표 지시: Kling 4.0·Happy Wan은 공식 홈페이지(Higgsfield API 모델 페이지 open.higgsfield.ai)의 정상가로 표기
-- Kling 4.0 참고→영상 정상가: 720p $0.157/s, 1080p $0.235/s (입력 영상 없을 때. 카탈로그의 $0.1257은 할인가)
-- Happy Wan 정상가: 480p $0.05, 720p $0.10, 1080p $0.20 /s (할인 표시 없음 — 지난번 '추정' 값이 정상가와 같음)
update public.price_book set usd = 0.157, source = '공식 정상가: open.higgsfield.ai Kling 4.0 Reference to Video (720p $0.157/s, 입력 영상 없을 때) 2026-12-16 · 할인가 $0.1257', updated_at = now()
 where provider = 'higgsfield' and unit = 'per_second' and model in ('kling-4.0-ref-720p', 'kling-4.0-i2v-720p', 'kling-4.0-t2v-720p');
update public.price_book set usd = 0.235, source = '공식 정상가: open.higgsfield.ai Kling 4.0 (1080p $0.235/s) 2026-12-16', updated_at = now()
 where provider = 'higgsfield' and unit = 'per_second' and model in ('kling-4.0-ref-1080p', 'kling-4.0-i2v-1080p', 'kling-4.0-t2v-1080p');
update public.price_book set source = '공식 정상가: open.higgsfield.ai Happy Wan (480p $0.05 · 720p $0.10 · 1080p $0.20 /s) 2026-12-16', updated_at = now()
 where provider = 'higgsfield' and unit = 'per_second' and model like 'happy-wan-%';
-- 이미 기록된 Kling 4.0 비용을 정상가로 다시 계산(시험 생성 1건)
update public.cost_events e set usd = round((p.usd * (e.qty->>'seconds')::numeric)::numeric, 6)
  from public.price_book p
 where e.provider = 'higgsfield' and e.model like 'kling-4.0-%' and p.provider = 'higgsfield' and p.model = e.model and p.unit = 'per_second'
   and (e.qty->>'seconds') is not null;
