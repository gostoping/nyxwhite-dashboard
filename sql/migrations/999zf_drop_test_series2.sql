-- 12/24 시험 시리즈 지우기 다시(jobs 표가 막았음)
do $$
declare sid uuid := 'ec9bd663-475f-44ac-8b8e-d760ca13fac7';
begin
  if not exists (select 1 from public.series where id = sid and title like 'ZZ 수정본 시험%') then return; end if;
  delete from public.jobs where episode_id in (select id from public.episodes where series_id = sid);
  delete from public.pipeline_tasks where series_id = sid or episode_id in (select id from public.episodes where series_id = sid);
  delete from public.script_versions where episode_id in (select id from public.episodes where series_id = sid);
  delete from public.bible_versions where entry_id in (select id from public.bible_entries where series_id = sid);
  delete from public.bible_entries where series_id = sid;
  delete from public.episodes where series_id = sid;
  delete from public.series where id = sid;
exception when others then
  raise notice '시험 시리즈 지우기 실패(무시): %', sqlerrm;
end $$;
