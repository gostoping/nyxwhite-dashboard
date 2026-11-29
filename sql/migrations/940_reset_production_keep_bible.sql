-- 대표 결정(2026-11-29): 쇼트 방식 시범을 처음부터 하려고 제작·영상 정보를 지운다.
-- 지우는 것: 모든 화의 제작(컷·테이크·씬 계획)·편집(타임라인·렌더)·제작/편집 작업·연출 메모·연속성 기록·배포 대기(공개 전) 완성본.
-- 남기는 것: 바이블 전부(인물·장소·소품·목소리·음악·사진 후보·감수 기록), 작품·화·대본(원고·정리본·확정본), 작가실 작업,
--            설정·가격표·비용 기록·감수 교훈·알림, 저장소 파일(영상·사진 파일은 지우지 않음 — 장면 사진 일부가 바이블 참고 사진으로 쓰임).
-- 지우기 전에 nyx_backup 스키마에 복사해 둔다(필요하면 되살릴 수 있게).
-- (GitHub Actions 시작 실패로 한 번 다시 올림)
create schema if not exists nyx_backup;
revoke all on schema nyx_backup from public;
do $$
declare
  kinds text[] := array['director','prep_cut','generate','store','video_review','assemble','edit_command','upscale','cut_review','bgm'];
  n_cut int; n_take int; n_task int; n_edit int; n_render int; n_note int; n_sp int; n_cont int; n_ep int;
begin
  create table if not exists nyx_backup.production_cuts_20261129 as select * from public.production_cuts;
  create table if not exists nyx_backup.production_takes_20261129 as select * from public.production_takes;
  create table if not exists nyx_backup.scene_packages_20261129 as select * from public.scene_packages;
  create table if not exists nyx_backup.edit_projects_20261129 as select * from public.edit_projects;
  create table if not exists nyx_backup.edit_renders_20261129 as select * from public.edit_renders;
  create table if not exists nyx_backup.episode_notes_20261129 as select * from public.episode_notes;
  create table if not exists nyx_backup.continuity_logs_20261129 as select * from public.continuity_logs;
  execute format('create table if not exists nyx_backup.pipeline_tasks_20261129 as select * from public.pipeline_tasks where kind = any(%L::text[]) or cut_id is not null or take_id is not null', kinds);

  delete from public.pipeline_tasks where kind = any(kinds) or cut_id is not null or take_id is not null;
  get diagnostics n_task = row_count;
  -- 배포 탭: 아직 공개하지 않은 완성본(배포 대기·보류)만 지운다. 예약·공개된 것은 기록으로 남긴다
  create table if not exists nyx_backup.releases_20261129 as select * from public.releases;
  delete from public.releases where status in ('ready', 'hold');
  delete from public.edit_renders; get diagnostics n_render = row_count;
  delete from public.edit_projects; get diagnostics n_edit = row_count;
  select count(*) into n_take from public.production_takes;
  delete from public.production_takes;
  delete from public.production_cuts; get diagnostics n_cut = row_count;
  delete from public.scene_packages; get diagnostics n_sp = row_count;
  delete from public.continuity_logs; get diagnostics n_cont = row_count;
  delete from public.episode_notes; get diagnostics n_note = row_count;

  -- 화 상태: 제작·편집 단계였던 화는 '준비'(확정 대본 있음) 또는 '집필'로
  update public.episodes e set status = case when exists (select 1 from public.script_versions s where s.episode_id = e.id and s.status = 'confirmed') then 'ready' else 'writing' end
   where e.status in ('in_production', 'review', 'approved', 'editing', 'done');
  get diagnostics n_ep = row_count;

  raise notice '제작 초기화(바이블·대본 유지): 컷 %개(테이크 %개) · 씬 계획 %개 · 작업 %개 · 편집 %개(렌더 %개) · 연출 메모 %개 · 연속성 기록 %개 지움 · 화 %개를 준비 상태로',
    n_cut, n_take, n_sp, n_task, n_edit, n_render, n_note, n_cont, n_ep;
end $$;
