-- 대표 지시(2026-12-28): 자동 실행은 누른 순서대로. 다른 화 실행을 멈추지 않고 차례를 기다린다.
-- 같은 화를 다시 누르면 그 화의 이전 실행만 새 것으로 바꾼다.
alter table public.auto_runs drop constraint if exists auto_runs_status_check;
alter table public.auto_runs add constraint auto_runs_status_check check (status in ('running','paused','done','stopped','queued'));

create or replace function public.nyx_auto_start(p_series uuid, p_episodes uuid[], p_from int, p_to int, p_budget int) returns uuid
language plpgsql security definer set search_path = public as $$
declare v_id uuid; v_busy boolean;
begin
  if not public.nyx_is_owner() then raise exception '대표만 자동 실행을 시작할 수 있습니다'; end if;
  if coalesce(array_length(p_episodes, 1), 0) = 0 then raise exception '화를 하나 이상 고르세요'; end if;
  -- 같은 화가 들어 있는 이전 실행(진행·일시정지·대기)만 새 것으로 바꾼다
  update public.auto_runs set status = 'stopped', finished_at = now(), updated_at = now()
   where series_id = p_series and status in ('running', 'paused', 'queued') and episode_ids && p_episodes;
  select exists(select 1 from public.auto_runs where series_id = p_series and status in ('running', 'paused')) into v_busy;
  insert into public.auto_runs (series_id, episode_ids, from_stage, to_stage, budget_krw, status)
  values (p_series, p_episodes, p_from, p_to, p_budget, case when v_busy then 'queued' else 'running' end) returning id into v_id;
  if not v_busy then
    insert into public.pipeline_tasks (kind, payload) values ('auto_run', jsonb_build_object('run_id', v_id));
  end if;
  return v_id;
end $$;

-- 앞 실행이 끝나거나 멈추면(일시정지 아님) 그 시리즈에서 가장 먼저 누른 대기 실행을 시작
create or replace function public.nyx_auto_next() returns trigger
language plpgsql security definer set search_path = public as $$
declare v_next uuid;
begin
  if new.status in ('done', 'stopped') and old.status in ('running', 'paused') then
    if not exists (select 1 from public.auto_runs where series_id = new.series_id and status in ('running', 'paused') and id <> new.id) then
      select id into v_next from public.auto_runs where series_id = new.series_id and status = 'queued' order by created_at limit 1;
      if v_next is not null then
        update public.auto_runs set status = 'running', started_at = now(), updated_at = now() where id = v_next;
        insert into public.pipeline_tasks (kind, payload) values ('auto_run', jsonb_build_object('run_id', v_next));
      end if;
    end if;
  end if;
  return new;
end $$;
drop trigger if exists nyx_auto_next on public.auto_runs;
create trigger nyx_auto_next after update of status on public.auto_runs for each row execute function public.nyx_auto_next();

-- 대기 중인 실행도 취소할 수 있게
create or replace function public.nyx_auto_control(p_id uuid, p_action text) returns void
language plpgsql security definer set search_path = public as $$
begin
  if not public.nyx_is_owner() then raise exception '대표만 바꿀 수 있습니다'; end if;
  if p_action = 'pause' then
    update public.auto_runs set status = 'paused', updated_at = now() where id = p_id and status = 'running';
  elsif p_action = 'resume' then
    update public.auto_runs set status = 'running', updated_at = now() where id = p_id and status = 'paused';
    if not exists (select 1 from public.pipeline_tasks where kind = 'auto_run' and payload->>'run_id' = p_id::text and status in ('queued', 'running')) then
      insert into public.pipeline_tasks (kind, payload) values ('auto_run', jsonb_build_object('run_id', p_id));
    end if;
  elsif p_action = 'stop' then
    update public.auto_runs set status = 'stopped', finished_at = now(), updated_at = now() where id = p_id and status in ('running', 'paused', 'queued');
  elsif p_action = 'kick' then
    if not exists (select 1 from public.pipeline_tasks where kind = 'auto_run' and payload->>'run_id' = p_id::text and status in ('queued', 'running')) then
      insert into public.pipeline_tasks (kind, payload) values ('auto_run', jsonb_build_object('run_id', p_id));
    end if;
  else raise exception '모르는 동작: %', p_action;
  end if;
end $$;
notify pgrst, 'reload schema';
