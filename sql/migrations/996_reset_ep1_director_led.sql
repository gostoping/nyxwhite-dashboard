-- 대표 지시(2026-11-30 14:29 "대본과 바이블을 제외하고 다 삭제하고 다시 3씬까지"): 감독 중심 구조(agent 1.50)로 1화를 처음부터 다시 만들기 위해 1화 제작·편집 자료를 지운다.
-- 지우는 것(1화만): 컷 설계·테이크(감수 기록 포함)·씬 계획·연결 기록·편집 프로젝트·렌더·배포 대기 완성본, 1화 제작·편집 작업, 재제작 승인 요청(컷과 함께).
-- 남기는 것: 대본(원고 v1·정리본), 바이블 전부, 비용 기록, 감독 교훈, 연출 메모, 다른 화, 저장소 파일.
-- 지우기 전에 nyx_backup 스키마에 복사해 둔다(_20261130b).
create schema if not exists nyx_backup;
revoke all on schema nyx_backup from public;
do $$
declare
  ep uuid := '26865e67-db32-42e5-a1b3-8a3019c8c300';
  kinds text[] := array['director','prep_cut','generate','store','video_review','assemble','edit_command','upscale','cut_review','bgm','writers_room'];
  n_cut int; n_take int; n_task int; n_edit int; n_render int; n_sp int; n_cont int; n_rel int;
begin
  create table if not exists nyx_backup.e01_production_cuts_20261130b as select * from public.production_cuts where episode_id = ep;
  create table if not exists nyx_backup.e01_production_takes_20261130b as select t.* from public.production_takes t join public.production_cuts c on c.id = t.cut_id where c.episode_id = ep;
  create table if not exists nyx_backup.e01_scene_packages_20261130b as select * from public.scene_packages where episode_id = ep;
  create table if not exists nyx_backup.e01_edit_projects_20261130b as select * from public.edit_projects where episode_id = ep;
  create table if not exists nyx_backup.e01_edit_renders_20261130b as select r.* from public.edit_renders r join public.edit_projects p on p.id = r.project_id where p.episode_id = ep;
  create table if not exists nyx_backup.e01_continuity_logs_20261130b as select * from public.continuity_logs where episode_id = ep;
  create table if not exists nyx_backup.e01_releases_20261130b as select * from public.releases where episode_id = ep;
  create table if not exists nyx_backup.e01_pipeline_tasks_20261130b as select * from public.pipeline_tasks where episode_id = ep;

  -- 1화의 남은 대기·실행 중 일은 취소, 제작 일 기록은 백업 후 지움(컷이 지워지면 어차피 함께 지워짐)
  update public.pipeline_tasks set status = 'cancelled' where episode_id = ep and status in ('queued', 'running');
  delete from public.pipeline_tasks where episode_id = ep and (kind = any(kinds) or cut_id is not null or take_id is not null) and kind <> 'writers_room';
  get diagnostics n_task = row_count;
  delete from public.releases where episode_id = ep and status in ('ready', 'hold'); get diagnostics n_rel = row_count;
  delete from public.edit_renders r using public.edit_projects p where p.id = r.project_id and p.episode_id = ep; get diagnostics n_render = row_count;
  delete from public.edit_projects where episode_id = ep; get diagnostics n_edit = row_count;
  update public.production_cuts set best_take_id = null where episode_id = ep;
  delete from public.production_takes t using public.production_cuts c where c.id = t.cut_id and c.episode_id = ep; get diagnostics n_take = row_count;
  delete from public.production_cuts where episode_id = ep; get diagnostics n_cut = row_count;
  delete from public.scene_packages where episode_id = ep; get diagnostics n_sp = row_count;
  delete from public.continuity_logs where episode_id = ep; get diagnostics n_cont = row_count;
  update public.episodes set status = 'writing' where id = ep;

  raise notice '1화 정리(2차): 컷 %개 · 테이크 %개 · 씬 계획 %개 · 연결 기록 %개 · 편집 %개(렌더 %개) · 배포 대기 %개 · 작업 %개',
    n_cut, n_take, n_sp, n_cont, n_edit, n_render, n_rel, n_task;
end $$;
