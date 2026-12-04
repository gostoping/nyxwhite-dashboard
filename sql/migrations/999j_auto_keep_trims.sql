-- 자동 타임라인: 대표가 손으로 자른 앞뒤(같은 테이크)는 다시 조립해도 그대로 지킨다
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
    'edit', (select jsonb_build_object('id', p.id, 'rev', p.rev, 'auto_key', p.timeline->'settings'->>'auto_key', 'clips', jsonb_array_length(coalesce(p.timeline->'clips', '[]')),
               'trims', (select coalesce(jsonb_object_agg(c->>'take_id', jsonb_build_object('in', c->'in', 'out', c->'out', 'src_len', c->'src_len')), '{}')
                         from jsonb_array_elements(coalesce(p.timeline->'clips', '[]')) c where c->>'take_id' is not null))
             from public.edit_projects p where p.episode_id = p_episode),
    'render', (select jsonb_build_object('id', r.id, 'status', r.status, 'rev', r.rev, 'error', r.error) from public.edit_renders r
               where r.episode_id = p_episode and r.kind = 'preview' order by r.created_at desc limit 1));
end $$;
