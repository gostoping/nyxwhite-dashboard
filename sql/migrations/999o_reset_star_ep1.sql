-- 대표 지시(2026-12-10): 《우리집 앞에 별똥별이 떨어졌다.》를 다시 제작하려고 제작 결과만 지운다(대표가 '제작 결과만' 선택).
-- 지우는 것(이 시리즈 1화): 생성 리스트(컷)·테이크(영상 기록)·씬 계획·연결 기록·편집 프로젝트·렌더·내레이션·배포 대기본,
--   다시 만들기 요청(홈), 제작·편집 작업 기록, 이 시리즈 자동 진행 기록.
-- 남기는 것: 대본(원고·확정본), 바이블 전부(인물·장소·소품·사진), 비용 기록, 다른 시리즈, 저장소 파일(영상·사진 파일은 지우지 않음 — OneDrive 씬 폴더에도 있음).
-- 지우기 전에 nyx_backup 스키마에 복사해 둔다(필요하면 되살릴 수 있게).
create schema if not exists nyx_backup;
revoke all on schema nyx_backup from public;
do $$
declare
  sid uuid := '29dd860c-0d79-4435-b691-597a2b42de7a';
  ep uuid;
  kinds text[] := array['director','prep_cut','generate','store','video_review','assemble','edit_command','upscale','cut_review','bgm','auto_run','script_review','narration'];
  n_cut int := 0; n_take int := 0; n_task int := 0; n_edit int := 0; n_render int := 0; n_sp int := 0; n_cont int := 0; n_rel int := 0; n_rr int := 0; n_nar int := 0; n_run int := 0; x int;
begin
  if not exists (select 1 from public.series where id = sid) then raise notice '시리즈 없음 — 건너뜀'; return; end if;
  create table if not exists nyx_backup.star_production_cuts_20261210 as select * from public.production_cuts c where c.episode_id in (select id from public.episodes where series_id = sid);
  create table if not exists nyx_backup.star_production_takes_20261210 as select t.* from public.production_takes t join public.production_cuts c on c.id = t.cut_id where c.episode_id in (select id from public.episodes where series_id = sid);
  create table if not exists nyx_backup.star_scene_packages_20261210 as select * from public.scene_packages where episode_id in (select id from public.episodes where series_id = sid);
  create table if not exists nyx_backup.star_edit_projects_20261210 as select * from public.edit_projects where episode_id in (select id from public.episodes where series_id = sid);
  create table if not exists nyx_backup.star_edit_renders_20261210 as select r.* from public.edit_renders r join public.edit_projects p on p.id = r.project_id where p.episode_id in (select id from public.episodes where series_id = sid);
  create table if not exists nyx_backup.star_continuity_logs_20261210 as select * from public.continuity_logs where episode_id in (select id from public.episodes where series_id = sid);
  create table if not exists nyx_backup.star_releases_20261210 as select * from public.releases where episode_id in (select id from public.episodes where series_id = sid);
  create table if not exists nyx_backup.star_narration_clips_20261210 as select * from public.narration_clips where episode_id in (select id from public.episodes where series_id = sid);
  create table if not exists nyx_backup.star_remake_requests_20261210 as select * from public.remake_requests where episode_id in (select id from public.episodes where series_id = sid);
  create table if not exists nyx_backup.star_pipeline_tasks_20261210 as select * from public.pipeline_tasks where episode_id in (select id from public.episodes where series_id = sid);
  create table if not exists nyx_backup.star_auto_runs_20261210 as select * from public.auto_runs where series_id = sid;

  for ep in select id from public.episodes where series_id = sid loop
    update public.pipeline_tasks set status = 'cancelled' where episode_id = ep and status in ('queued', 'running');
    delete from public.pipeline_tasks where episode_id = ep and (kind = any(kinds) or cut_id is not null or take_id is not null) and kind <> 'writers_room';
    get diagnostics x = row_count; n_task := n_task + x;
    delete from public.remake_requests where episode_id = ep; get diagnostics x = row_count; n_rr := n_rr + x;
    delete from public.releases where episode_id = ep and status in ('ready', 'hold'); get diagnostics x = row_count; n_rel := n_rel + x;
    delete from public.edit_renders r using public.edit_projects p where p.id = r.project_id and p.episode_id = ep; get diagnostics x = row_count; n_render := n_render + x;
    delete from public.edit_projects where episode_id = ep; get diagnostics x = row_count; n_edit := n_edit + x;
    delete from public.narration_clips where episode_id = ep; get diagnostics x = row_count; n_nar := n_nar + x;
    update public.production_cuts set best_take_id = null where episode_id = ep;
    delete from public.production_takes t using public.production_cuts c where c.id = t.cut_id and c.episode_id = ep; get diagnostics x = row_count; n_take := n_take + x;
    delete from public.production_cuts where episode_id = ep; get diagnostics x = row_count; n_cut := n_cut + x;
    delete from public.scene_packages where episode_id = ep; get diagnostics x = row_count; n_sp := n_sp + x;
    delete from public.continuity_logs where episode_id = ep; get diagnostics x = row_count; n_cont := n_cont + x;
    update public.episodes e set status = case when exists (select 1 from public.script_versions s where s.episode_id = e.id and s.status = 'confirmed') then 'ready' else 'writing' end where e.id = ep;
  end loop;
  update public.pipeline_tasks set status = 'cancelled' where kind = 'auto_run' and status in ('queued', 'running')
     and (payload->>'run_id')::uuid in (select id from public.auto_runs where series_id = sid);
  delete from public.auto_runs where series_id = sid; get diagnostics n_run = row_count;

  raise notice '별똥별 제작 결과 정리: 컷 %개 · 테이크 %개 · 씬 계획 %개 · 연결 기록 %개 · 편집 %개(렌더 %개) · 내레이션 %개 · 배포 대기 %개 · 다시 만들기 요청 %개 · 작업 %개 · 자동 진행 %개',
    n_cut, n_take, n_sp, n_cont, n_edit, n_render, n_nar, n_rel, n_rr, n_task, n_run;
end $$;
