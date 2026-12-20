-- 자동생성 사슬이 멈추지 않게(대표 요청 2026-12-20): 후보가 나왔는데 일정 시간(10분) 적용되지 않고 '선택 대기'로 남으면
-- 에이전트가 추천 사진으로 등록하고 다음 사람으로 넘어간다. 시리즈마다 가장 최근 사슬의 후보만(예전 사슬을 되살리지 않음)
create or replace function public.agent_cast_stale(p_token text, p_minutes int default 10) returns jsonb
language plpgsql security definer set search_path = public as $$
declare v jsonb;
begin
  if public.nyx_agent_device(p_token) is null then raise exception 'invalid agent token'; end if;
  with latest as (
    select e.series_id, max(d.cast_since) as since
      from public.photo_designs d join public.bible_entries e on e.id = d.entry_id
     where d.cast_since is not null group by e.series_id
  ), c as (
    select d.id from public.photo_designs d
      join public.bible_entries e on e.id = d.entry_id
      join latest l on l.series_id = e.series_id and l.since = d.cast_since
     where d.auto_apply and d.status = 'ready'
       and coalesce(jsonb_array_length(d.previews), 0) > 0
       and d.updated_at < now() - make_interval(mins => greatest(p_minutes, 3))
     order by d.updated_at limit 3
     for update of d skip locked
  ), u as (
    update public.photo_designs d set updated_at = now(),
           review = coalesce(d.review, '{}'::jsonb) || jsonb_build_object('stale_auto_at', now())
      from c where d.id = c.id returning d.id
  )
  select coalesce(jsonb_agg(jsonb_build_object('id', u.id)), '[]'::jsonb) into v from u;
  return v;
end $$;
revoke all on function public.agent_cast_stale(text, int) from public;
grant execute on function public.agent_cast_stale(text, int) to anon, authenticated;
notify pgrst, 'reload schema';
