-- 한 일이 두 컴퓨터에서 동시에 돌던 문제(2026-11-29, 1화 감독 설계):
-- 맡은 컴퓨터가 잠시 인터넷이 끊겨 5분 넘게 신호가 없으면 다른 컴퓨터가 다시 맡는데, 처음 컴퓨터도 연결이 돌아오면 끝까지 해서 결과를 저장했다
-- (비용 두 번, 나중에 저장한 쪽이 먼저 저장한 설계를 덮어씀). 에이전트가 저장 직전·진행 중에 "이 일이 아직 내 것인가"를 묻는다.
create or replace function public.agent_task_mine(p_token text, p_id uuid) returns boolean
language sql security definer set search_path = public as $$
  select exists (select 1 from public.pipeline_tasks
                  where id = p_id and status = 'running' and device_id = public.nyx_agent_device(p_token));
$$;
revoke all on function public.agent_task_mine(text, uuid) from public;
grant execute on function public.agent_task_mine(text, uuid) to anon, authenticated;
