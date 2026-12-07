-- 대표 요청(12/7): 말투·늘어짐 규칙을 넣고 다시 설계하기 전에 지금 만든 영상·생성 리스트·편집을 그대로 백업(지우지 않음, 화면도 그대로)
create schema if not exists nyx_backup;
create table if not exists nyx_backup.production_cuts_20261207 as select * from public.production_cuts;
create table if not exists nyx_backup.production_takes_20261207 as select * from public.production_takes;
create table if not exists nyx_backup.edit_projects_20261207 as select * from public.edit_projects;
create table if not exists nyx_backup.edit_renders_20261207 as select * from public.edit_renders;
create table if not exists nyx_backup.script_versions_20261207 as select * from public.script_versions;
create table if not exists nyx_backup.story_proposals_20261207 as select * from public.story_proposals;
create table if not exists nyx_backup.auto_runs_20261207 as select * from public.auto_runs;

-- 백업이 제대로 됐는지 대표 화면에서 확인할 수 있게(개수만)
create or replace function public.nyx_backup_counts(p_tag text) returns jsonb
language plpgsql stable security definer set search_path = public, nyx_backup as $$
declare r jsonb := '{}'::jsonb; t text; n bigint;
begin
  if not public.nyx_is_owner() then raise exception '대표만 볼 수 있습니다'; end if;
  if p_tag !~ '^[0-9]{8}$' then raise exception '날짜 형식이 아닙니다'; end if;
  for t in select table_name from information_schema.tables where table_schema = 'nyx_backup' and table_name like '%\_' || p_tag loop
    execute format('select count(*) from nyx_backup.%I', t) into n;
    r := r || jsonb_build_object(t, n);
  end loop;
  return r;
end $$;
revoke all on function public.nyx_backup_counts(text) from public, anon;
grant execute on function public.nyx_backup_counts(text) to authenticated;
