-- 대표 지시(2026-12-10 "그럼 바이블도 없애줘"): 《우리집 앞에 별똥별이 떨어졌다.》 바이블(인물·장소·소품·배경·스타일, 사진·목소리 후보 포함)을 지운다.
-- 남기는 것: 대본(원고·확정본), 비용 기록, 저장소 파일(사진 파일은 지우지 않음).
-- 지우기 전에 nyx_backup 스키마에 복사해 둔다(필요하면 되살릴 수 있게).
create schema if not exists nyx_backup;
revoke all on schema nyx_backup from public;
do $$
declare
  sid uuid := '29dd860c-0d79-4435-b691-597a2b42de7a';
  ids uuid[]; n_e int; n_task int;
begin
  if not exists (select 1 from public.series where id = sid) then raise notice '시리즈 없음 — 건너뜀'; return; end if;
  select coalesce(array_agg(id), '{}') into ids from public.bible_entries where series_id = sid;
  create table if not exists nyx_backup.star_bible_entries_20261210 as select * from public.bible_entries where series_id = sid;
  create table if not exists nyx_backup.star_bible_versions_20261210 as select * from public.bible_versions where entry_id = any(ids);
  create table if not exists nyx_backup.star_photo_designs_20261210 as select * from public.photo_designs where entry_id = any(ids);
  create table if not exists nyx_backup.star_voice_designs_20261210 as select * from public.voice_designs where entry_id = any(ids);
  create table if not exists nyx_backup.star_bible_reviews_20261210 as select * from public.bible_reviews where entry_id = any(ids);
  create table if not exists nyx_backup.star_bible_tasks_20261210 as select * from public.pipeline_tasks
    where (series_id = sid or payload->>'series_id' = sid::text or coalesce(payload->>'entry_id', '') = any(ids::text[]))
      and kind in ('bible_extract','bible_prompt','bible_suggest','bible_place','gpt_cast','photo_design','photo_set','photo_describe','coord_review','voice_cast','voice_design','voice_save');

  update public.pipeline_tasks set status = 'cancelled'
   where status in ('queued', 'running') and (series_id = sid or payload->>'series_id' = sid::text or coalesce(payload->>'entry_id', '') = any(ids::text[]));
  delete from public.pipeline_tasks
   where (series_id = sid or payload->>'series_id' = sid::text or coalesce(payload->>'entry_id', '') = any(ids::text[]))
     and kind in ('bible_extract','bible_prompt','bible_suggest','bible_place','gpt_cast','photo_design','photo_set','photo_describe','coord_review','voice_cast','voice_design','voice_save');
  get diagnostics n_task = row_count;
  update public.bible_entries set same_as = null where series_id = sid;
  delete from public.bible_entries where series_id = sid; get diagnostics n_e = row_count;   -- 버전·사진 후보·목소리·감수는 함께 지워짐
  raise notice '별똥별 바이블 정리: 항목 %개 · 바이블 작업 기록 %개 (백업 nyx_backup.star_*_20261210)', n_e, n_task;
end $$;
