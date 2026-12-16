-- 12/16 단가표 점검: 새로 붙인 영상 모델(Kling 4.0·Happy Wan 참고→영상), GPT Image 2.6, ElevenLabs v3 대사 읽기 단가가 없어
-- 기록 금액이 ₩0으로 남던 것을 채운다. Higgsfield API 카탈로그(2026-12-16)는 모델당 가장 낮은 해상도 단가만 보여 줘서
-- 나머지 해상도는 Higgsfield 크레딧 비율로 추정했다(source에 '추정' 표시 — 결제 내역 보고 고칠 것).
alter table public.price_book drop constraint if exists price_book_unit_check;
alter table public.price_book add constraint price_book_unit_check
  check (unit in ('per_second','per_1m_input_tokens','per_1m_output_tokens','per_image','per_call','per_month','per_1k_characters'));
insert into public.price_book (provider, model, unit, usd, label, source) values
  ('higgsfield', 'kling-4.0-ref-720p',  'per_second', 0.1257, 'Kling 4.0 참고이미지→영상 720p', 'Higgsfield API 카탈로그 2026-12-16 ($0.1257/s)'),
  ('higgsfield', 'kling-4.0-ref-1080p', 'per_second', 0.1886, 'Kling 4.0 참고이미지→영상 1080p', '추정: 720p × 1.5 (Kling 1080p 비율) — 확인 후 수정'),
  ('higgsfield', 'happy-wan-ref-480p',  'per_second', 0.05,   'Happy Wan 참고이미지→영상 480p', 'Higgsfield API 카탈로그 2026-12-16 ($0.05/s)'),
  ('higgsfield', 'happy-wan-ref-720p',  'per_second', 0.10,   'Happy Wan 참고이미지→영상 720p', '추정: Higgsfield 크레딧 비율(720p 3.5 / 1080p 6.75 크레딧/초) — 확인 후 수정'),
  ('higgsfield', 'happy-wan-ref-1080p', 'per_second', 0.20,   'Happy Wan 참고이미지→영상 1080p', '추정: Higgsfield 크레딧 비율 — 확인 후 수정'),
  ('higgsfield', 'happy-wan-t2v-480p',  'per_second', 0.05,   'Happy Wan 글→영상 480p', 'Higgsfield API 카탈로그 2026-12-16 ($0.05/s)'),
  ('higgsfield', 'happy-wan-t2v-720p',  'per_second', 0.10,   'Happy Wan 글→영상 720p', '추정 — 확인 후 수정'),
  ('higgsfield', 'happy-wan-t2v-1080p', 'per_second', 0.20,   'Happy Wan 글→영상 1080p', '추정 — 확인 후 수정'),
  ('openai', 'gpt-image-2.6-sunburst', 'per_1m_input_tokens',  8,  'GPT Image 2.6 입력(사진 기준, 글은 $5)', 'OpenAI 가격표 2026-12'),
  ('openai', 'gpt-image-2.6-sunburst', 'per_1m_output_tokens', 30, 'GPT Image 2.6 출력(그림)', 'OpenAI 가격표 2026-12'),
  ('elevenlabs', 'eleven_v3', 'per_1k_characters', 0.08, 'ElevenLabs v3 대사 읽기', 'ElevenLabs API 가격 2026-12 ($0.08/1K자)')
on conflict (provider, model, unit) do update set usd = excluded.usd, label = excluded.label, source = excluded.source, updated_at = now();

-- Kling 4.0 사진→영상·글→영상: 11월에 '확인 후 수정'으로 넣은 값을 API 카탈로그 값으로
update public.price_book set usd = 0.1257, source = 'Higgsfield API 카탈로그 2026-12-16 ($0.1257/s)', updated_at = now()
 where provider = 'higgsfield' and model in ('kling-4.0-i2v-720p', 'kling-4.0-t2v-720p') and unit = 'per_second';
update public.price_book set usd = 0.1886, source = '추정: 720p × 1.5 — 확인 후 수정', updated_at = now()
 where provider = 'higgsfield' and model in ('kling-4.0-i2v-1080p', 'kling-4.0-t2v-1080p') and unit = 'per_second';

-- 금액 없이 남은 기록 채우기(같은 단가로 다시 계산)
update public.cost_events e set usd = round((p.usd * (e.qty->>'seconds')::numeric)::numeric, 6)
  from public.price_book p
 where e.usd is null and e.provider = 'higgsfield' and p.provider = 'higgsfield' and p.model = e.model and p.unit = 'per_second'
   and (e.qty->>'seconds') is not null;
update public.cost_events e set usd = round(((coalesce((e.qty->>'input_tokens')::numeric, 0) * 8 + coalesce((e.qty->>'output_tokens')::numeric, 0) * 30) / 1e6)::numeric, 6)
 where e.usd is null and e.provider = 'openai' and e.model like 'gpt-image-2.6%';
update public.cost_events e set usd = round((coalesce((e.qty->>'characters')::numeric, 0) * 0.08 / 1000)::numeric, 6)
 where e.usd is null and e.provider = 'elevenlabs' and e.model = 'eleven_v3';

-- 제작 설정에서 영상 모델·해상도를 바꾸면 아직 안 만든 생성(새 방식)의 예상 비용을 새 모델 단가로 다시 계산
create or replace function public.nyx_recalc_cut_est() returns int
language plpgsql security definer set search_path = public as $$
declare g jsonb; vm text; res text; n int;
begin
  if auth.uid() is null then raise exception 'login required'; end if;
  select value into g from public.app_settings where key = 'generation';
  vm := coalesce(nullif(g->>'video_model', ''), 'seedance-2.5');
  if vm not in ('seedance-2.5', 'kling-4.0', 'happy-wan') then vm := 'seedance-2.5'; end if;
  update public.production_cuts c
     set est_usd = round((c.seconds * p.usd)::numeric, 4)
    from public.price_book p
   where p.provider = 'higgsfield' and p.unit = 'per_second'
     and p.model = vm || '-ref-' || case when vm = 'kling-4.0' and coalesce(nullif(c.resolution, ''), '480p') = '480p' then '720p'
                                          else coalesce(nullif(c.resolution, ''), '480p') end
     and c.staging->>'method' = 'multishot' and c.best_take_id is null and c.status <> 'cancelled' and c.seconds is not null;
  get diagnostics n = row_count;
  return n;
end $$;
revoke all on function public.nyx_recalc_cut_est() from public;
grant execute on function public.nyx_recalc_cut_est() to authenticated;
notify pgrst, 'reload schema';
