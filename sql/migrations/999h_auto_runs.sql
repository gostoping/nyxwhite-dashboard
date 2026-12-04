-- 대표 결정(12/4): 자동화 먼저. "어디서부터 어디까지" 구간 자동 실행(대본 → 바이블 소재 → 프롬프트 → 영상 → 타임라인 → 결과물)
-- 시작할 때 대표가 정한 범위·예산 안에서만 에이전트가 단계를 이어서 진행한다. 대표 확인이 꼭 필요한 것만 멈추고 홈 '오늘 할 일'에 올린다.

-- 0) 빠져 있던 비용 기록: 감독(Claude)과 GPT 이미지가 stage 제약에 걸려 조용히 버려지고 있었다
alter table public.cost_events drop constraint if exists cost_events_stage_check;
alter table public.cost_events add constraint cost_events_stage_check check (stage in (
  'script_revision','cut_card','prompt_review','keyframe','keyframe_review','video','video_review',
  'final_review','evaluate','upscale','subtitle','audio','edit','directive','localization','fixed','other',
  'director','image','auto'));

-- 1) 자동 실행
create table if not exists public.auto_runs (
  id           uuid primary key default gen_random_uuid(),
  series_id    uuid references public.series(id) on delete cascade,
  episode_ids  uuid[] not null,
  from_stage   int not null check (from_stage between 0 and 5),
  to_stage     int not null check (to_stage between 0 and 5),
  budget_krw   int not null check (budget_krw >= 0),
  spent_krw    int not null default 0,
  status       text not null default 'running' check (status in ('running','paused','done','stopped')),
  state        jsonb not null default '{}'::jsonb,     -- 화별: {stage, waiting:{kind,text,cut_id}, done, tries:{...}}
  log          jsonb not null default '[]'::jsonb,     -- [{at, text}] 최근 80개
  started_at   timestamptz not null default now(),
  finished_at  timestamptz,
  created_at   timestamptz not null default now(),
  updated_at   timestamptz not null default now(),
  check (to_stage >= from_stage)
);
create index if not exists auto_runs_status on public.auto_runs(status, created_at desc);
alter table public.auto_runs enable row level security;
drop policy if exists nyx_read on public.auto_runs;
drop policy if exists nyx_owner on public.auto_runs;
create policy nyx_read on public.auto_runs for select to authenticated using (public.nyx_is_member());
create policy nyx_owner on public.auto_runs for all to authenticated using (public.nyx_is_owner()) with check (public.nyx_is_owner());
grant select, insert, update, delete on public.auto_runs to authenticated;

alter table public.pipeline_tasks drop constraint if exists pipeline_tasks_kind_check;
alter table public.pipeline_tasks add constraint pipeline_tasks_kind_check
  check (kind in ('writers_room','director','prep_cut','generate','store','video_review','bgm','voice_design','voice_save','voice_cast',
                  'assemble','edit_command','photo_design','photo_set','bible_extract','photo_describe','bible_place','bible_prompt','api_check','bible_suggest','upscale',
                  'coord_review','cut_review','balance_check','narration','song_analyze','gpt_cast','auto_run'));

-- 에이전트: 실행 읽기·고치기
create or replace function public.agent_auto_get(p_token text, p_id uuid) returns jsonb
language plpgsql stable security definer set search_path = public as $$
begin
  if public.nyx_agent_device(p_token) is null then raise exception 'invalid agent token'; end if;
  return (select to_jsonb(r) || jsonb_build_object(
            'episodes', (select coalesce(jsonb_agg(jsonb_build_object('id', e.id, 'number', e.number, 'title', e.title) order by e.number), '[]')
                         from public.episodes e where e.id = any(r.episode_ids)),
            'krw_per_usd', (select krw_per_usd from public.cost_settings where id = 1),
            'spent', (select coalesce(sum(coalesce(c.krw, c.usd * (select krw_per_usd from public.cost_settings where id = 1))), 0)
                      from public.cost_events c where c.episode_id = any(r.episode_ids) and c.occurred_at >= r.started_at))
          from public.auto_runs r where r.id = p_id);
end $$;

create or replace function public.agent_auto_update(p_token text, p_id uuid, p jsonb) returns void
language plpgsql security definer set search_path = public as $$
begin
  if public.nyx_agent_device(p_token) is null then raise exception 'invalid agent token'; end if;
  update public.auto_runs set
    status = coalesce(p->>'status', status),
    state = coalesce(p->'state', state),
    spent_krw = coalesce((p->>'spent_krw')::int, spent_krw),
    finished_at = case when p->>'status' in ('done', 'stopped') then now() else finished_at end,
    log = case when p ? 'log' then (select coalesce(jsonb_agg(x), '[]') from (
            select x from jsonb_array_elements(jsonb_build_array(jsonb_build_object('at', now(), 'text', p->>'log')) || log) with ordinality as t(x, i)
            where i <= 80 order by i) s) else log end,
    updated_at = now()
  where id = p_id;
end $$;

-- 화 하나의 지금 상태(한 번에): 대본·제안·컷·작업·편집·결과물
create or replace function public.agent_auto_state(p_token text, p_episode uuid) returns jsonb
language plpgsql stable security definer set search_path = public as $$
declare v_conf record; v_draft uuid;
begin
  if public.nyx_agent_device(p_token) is null then raise exception 'invalid agent token'; end if;
  select id, version_no, confirmed_at into v_conf from public.script_versions where episode_id = p_episode and status = 'confirmed' order by version_no desc limit 1;
  select id into v_draft from public.script_versions where episode_id = p_episode and status = 'draft'
    and (v_conf.confirmed_at is null or created_at > v_conf.confirmed_at) order by created_at desc limit 1;
  return jsonb_build_object(
    'confirmed_id', v_conf.id, 'confirmed_no', v_conf.version_no, 'draft_id', v_draft,
    'proposals', (select count(*) from public.story_proposals where episode_id = p_episode and status = 'proposed'),
    'cuts', (select coalesce(jsonb_agg(jsonb_build_object('id', c.id, 'code', c.code, 'scene_no', c.scene_no, 'cut_no', c.cut_no, 'status', c.status,
               'best_take_id', c.best_take_id, 'ms', coalesce(c.staging->>'method', '') = 'multishot', 'auto_fix', coalesce((c.staging->>'auto_fix')::int, 0),
               'auto_skip', coalesce((c.staging->>'auto_skip')::boolean, false), 'fix_request', c.fix_request, 'est_usd', c.est_usd, 'seconds', c.seconds,
               'script_version_id', c.script_version_id, 'staging', c.staging, 'dialogue', c.dialogue,
               'take', (select jsonb_build_object('id', t.id, 'seconds', t.seconds, 'files', t.files, 'error', t.error) from public.production_takes t where t.id = c.best_take_id),
               'last_error', (select t.error from public.production_takes t where t.cut_id = c.id order by t.created_at desc limit 1))
               order by c.scene_no, c.cut_no), '[]') from public.production_cuts c where c.episode_id = p_episode and c.status <> 'cancelled'),
    'tasks', (select coalesce(jsonb_agg(jsonb_build_object('kind', t.kind, 'cut_id', t.cut_id, 'status', t.status, 'payload', t.payload)), '[]')
              from public.pipeline_tasks t where t.episode_id = p_episode and t.status in ('queued', 'running')),
    'edit', (select jsonb_build_object('id', p.id, 'rev', p.rev, 'auto_key', p.timeline->'settings'->>'auto_key', 'clips', jsonb_array_length(coalesce(p.timeline->'clips', '[]')))
             from public.edit_projects p where p.episode_id = p_episode),
    'render', (select jsonb_build_object('id', r.id, 'status', r.status, 'rev', r.rev, 'error', r.error) from public.edit_renders r
               where r.episode_id = p_episode and r.kind = 'preview' order by r.created_at desc limit 1));
end $$;

-- 대본: 자동 실행 안에서만 정리본 확정(흐름 제안이 남아 있으면 확정하지 않는다)
create or replace function public.agent_auto_confirm(p_token text, p_run uuid, p_id uuid) returns int
language plpgsql security definer set search_path = public as $$
declare v_ep uuid; v_no int;
begin
  if public.nyx_agent_device(p_token) is null then raise exception 'invalid agent token'; end if;
  if not exists (select 1 from public.auto_runs where id = p_run and status = 'running') then raise exception '자동 실행이 진행 중이 아닙니다'; end if;
  select episode_id into v_ep from public.script_versions where id = p_id and status = 'draft';
  if v_ep is null then raise exception '초안이 아닙니다'; end if;
  if not exists (select 1 from public.auto_runs where id = p_run and v_ep = any(episode_ids)) then raise exception '이 자동 실행의 화가 아닙니다'; end if;
  if exists (select 1 from public.story_proposals where episode_id = v_ep and status = 'proposed') then raise exception '흐름 변경 제안이 남아 있습니다'; end if;
  select coalesce(max(version_no), 0) + 1 into v_no from public.script_versions where episode_id = v_ep;
  update public.script_versions set status = 'superseded' where episode_id = v_ep and status = 'confirmed';
  update public.script_versions set status = 'confirmed', version_no = v_no, confirmed_at = now(), change_summary = '자동 실행에서 확정' where id = p_id;
  return v_no;
end $$;

-- 영상: 대표가 시작할 때 승인한 예산 안에서만 자동 생성(실행이 진행 중이고, 그 실행의 화일 때)
create or replace function public.agent_auto_generate(p_token text, p_run uuid, p_cut uuid, p_after_director boolean default false) returns uuid
language plpgsql security definer set search_path = public as $$
declare v_ep uuid; v_id uuid;
begin
  if public.nyx_agent_device(p_token) is null then raise exception 'invalid agent token'; end if;
  select episode_id into v_ep from public.production_cuts where id = p_cut;
  if not exists (select 1 from public.auto_runs where id = p_run and status = 'running' and v_ep = any(episode_ids) and to_stage >= 3) then
    raise exception '이 컷은 진행 중인 자동 실행(영상까지)에 속하지 않습니다';
  end if;
  if exists (select 1 from public.pipeline_tasks where cut_id = p_cut and kind = 'generate' and status in ('queued', 'running')) then return null; end if;
  update public.production_cuts set status = 'approved' where id = p_cut and status in ('designed', 'failed', 'hold');
  insert into public.pipeline_tasks (kind, episode_id, scene_no, cut_id, payload)
  select 'generate', episode_id, scene_no, id, jsonb_build_object('auto_run', p_run, 'after_director', p_after_director) from public.production_cuts where id = p_cut
  returning id into v_id;
  return v_id;
end $$;

-- 편집: 자동 타임라인(대표가 손댄 타임라인이어도 자동 실행이 '타임라인'을 포함하면 새로 조립 — 예전 것은 되돌리기용으로 남김)
create or replace function public.agent_auto_timeline(p_token text, p_run uuid, p_episode uuid, p_timeline jsonb, p_render boolean) returns jsonb
language plpgsql security definer set search_path = public as $$
declare v_proj uuid; v_rev int; v_render uuid;
begin
  if public.nyx_agent_device(p_token) is null then raise exception 'invalid agent token'; end if;
  if not exists (select 1 from public.auto_runs where id = p_run and status = 'running' and p_episode = any(episode_ids)) then raise exception '자동 실행이 진행 중이 아닙니다'; end if;
  perform pg_advisory_xact_lock(hashtext('auto_tl:' || p_episode::text));
  select id into v_proj from public.edit_projects where episode_id = p_episode;
  if p_timeline is not null then
    if v_proj is null then
      insert into public.edit_projects (episode_id, timeline) values (p_episode, p_timeline) returning id, rev into v_proj, v_rev;
    else
      insert into nyx_backup.edit_timeline_history (project_id, episode_id, timeline, rev)
        select id, episode_id, timeline, rev from public.edit_projects where id = v_proj and jsonb_array_length(coalesce(timeline->'clips', '[]')) > 0;
      update public.edit_projects set timeline = p_timeline, rev = rev + 1, updated_at = now() where id = v_proj returning rev into v_rev;
    end if;
  else
    select rev into v_rev from public.edit_projects where id = v_proj;
  end if;
  if p_render and v_proj is not null then
    insert into public.edit_renders (project_id, episode_id, kind, rev, timeline)
      select id, episode_id, 'preview', rev, timeline from public.edit_projects where id = v_proj returning id into v_render;
    insert into public.pipeline_tasks (kind, episode_id, payload) values ('assemble', p_episode, jsonb_build_object('render_id', v_render, 'auto', true, 'auto_run', p_run));
  end if;
  return jsonb_build_object('project_id', v_proj, 'rev', v_rev, 'render_id', v_render);
end $$;
create schema if not exists nyx_backup;
create table if not exists nyx_backup.edit_timeline_history (
  id uuid primary key default gen_random_uuid(), project_id uuid, episode_id uuid, timeline jsonb, rev int, saved_at timestamptz not null default now());

-- 대표 화면에서 시작: 실행 만들기 + 첫 진행 일 맡기기(한 시리즈에 진행 중인 실행은 하나)
create or replace function public.nyx_auto_start(p_series uuid, p_episodes uuid[], p_from int, p_to int, p_budget int) returns uuid
language plpgsql security definer set search_path = public as $$
declare v_id uuid;
begin
  if not public.nyx_is_owner() then raise exception '대표만 자동 실행을 시작할 수 있습니다'; end if;
  if coalesce(array_length(p_episodes, 1), 0) = 0 then raise exception '화를 하나 이상 고르세요'; end if;
  update public.auto_runs set status = 'stopped', finished_at = now(), updated_at = now() where series_id = p_series and status in ('running', 'paused');
  insert into public.auto_runs (series_id, episode_ids, from_stage, to_stage, budget_krw)
  values (p_series, p_episodes, p_from, p_to, p_budget) returning id into v_id;
  insert into public.pipeline_tasks (kind, payload) values ('auto_run', jsonb_build_object('run_id', v_id));
  return v_id;
end $$;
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
    update public.auto_runs set status = 'stopped', finished_at = now(), updated_at = now() where id = p_id and status in ('running', 'paused');
  elsif p_action = 'kick' then   -- 대표가 멈춘 항목을 정한 뒤 바로 다시 보게
    if not exists (select 1 from public.pipeline_tasks where kind = 'auto_run' and payload->>'run_id' = p_id::text and status in ('queued', 'running')) then
      insert into public.pipeline_tasks (kind, payload) values ('auto_run', jsonb_build_object('run_id', p_id));
    end if;
  else raise exception '모르는 동작: %', p_action;
  end if;
end $$;
-- 멈춘 생성 하나를 "이 생성 없이 진행"
create or replace function public.nyx_auto_skip_cut(p_cut uuid) returns void
language plpgsql security definer set search_path = public as $$
begin
  if not public.nyx_is_owner() then raise exception '대표만 바꿀 수 있습니다'; end if;
  update public.production_cuts set staging = coalesce(staging, '{}'::jsonb) || '{"auto_skip": true}'::jsonb where id = p_cut;
end $$;

do $$ declare f text; begin
  foreach f in array array['agent_auto_get(text, uuid)', 'agent_auto_update(text, uuid, jsonb)', 'agent_auto_state(text, uuid)', 'agent_auto_confirm(text, uuid, uuid)',
                           'agent_auto_generate(text, uuid, uuid, boolean)', 'agent_auto_timeline(text, uuid, uuid, jsonb, boolean)'] loop
    execute format('revoke all on function public.%s from public', f);
    execute format('grant execute on function public.%s to anon, authenticated', f);
  end loop;
  foreach f in array array['nyx_auto_start(uuid, uuid[], int, int, int)', 'nyx_auto_control(uuid, text)', 'nyx_auto_skip_cut(uuid)'] loop
    execute format('revoke all on function public.%s from public, anon', f);
    execute format('grant execute on function public.%s to authenticated', f);
  end loop;
end $$;
