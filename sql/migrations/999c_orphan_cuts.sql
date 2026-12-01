-- 영상 생성 일이 실패·사라졌는데 컷이 '생성 대기/생성 중'에 묶여 버튼이 사라지는 문제(12/1 DB 느려짐 때 11컷)
-- → 살아 있는 generate 일이 없고 15분 넘게 그대로인 컷은 '실패'로 돌려 제작 탭에 다시 승인 버튼이 나오게 한다.
create or replace function public.agent_fix_orphan_cuts(p_token text) returns integer
language plpgsql security definer set search_path = public as $$
declare n integer;
begin
  if public.nyx_agent_device(p_token) is null then raise exception 'invalid agent token'; end if;
  with o as (
    select c.id from public.production_cuts c
     where c.status in ('approved', 'generating')
       and c.updated_at < now() - interval '15 minutes'
       and not exists (select 1 from public.pipeline_tasks t
                        where t.cut_id = c.id and t.kind in ('generate', 'prep_cut') and t.status in ('queued', 'running'))
  )
  update public.production_cuts c set status = 'failed' from o where c.id = o.id;
  get diagnostics n = row_count;
  return n;
end $$;
revoke all on function public.agent_fix_orphan_cuts(text) from public;
grant execute on function public.agent_fix_orphan_cuts(text) to anon, authenticated;
