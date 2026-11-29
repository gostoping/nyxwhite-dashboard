-- 대표 요청(2026-11-29): 컴퓨터가 꺼져도 맡긴 일은 계속 돌아야 한다.
-- 에이전트가 긴 일(감독 컷 설계)의 '어디까지 했는지'(Anthropic Batch 번호, 끝난 씬 묶음의 설계)를 일(payload)에 적어 둔다.
-- 다른 컴퓨터(항상 켜진 서버윈도우 등)가 이어 받으면 처음부터 다시(비용 두 번) 하지 않고 여기서부터 이어 한다.
-- 지금 이 일을 맡은 컴퓨터만 적을 수 있다(다시 맡겨진 뒤 예전 컴퓨터가 덮어쓰지 않게). 적었으면 true.
create or replace function public.agent_task_note(p_token text, p_id uuid, p_patch jsonb) returns boolean
language plpgsql security definer set search_path = public as $$
declare v_dev uuid := public.nyx_agent_device(p_token); n int;
begin
  if v_dev is null then raise exception 'invalid agent token'; end if;
  if jsonb_typeof(p_patch) is distinct from 'object' then raise exception 'patch must be an object'; end if;
  update public.pipeline_tasks set payload = coalesce(payload, '{}'::jsonb) || p_patch
   where id = p_id and status = 'running' and device_id = v_dev;
  get diagnostics n = row_count;
  return n > 0;
end $$;
revoke all on function public.agent_task_note(text, uuid, jsonb) from public;
grant execute on function public.agent_task_note(text, uuid, jsonb) to anon, authenticated;
