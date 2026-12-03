-- 새 방식(멀티샷 생성): 생성 하나가 4~30초(Seedance 2.5 한 번 생성 최대 30초)
alter table public.production_cuts drop constraint if exists production_cuts_seconds_check;
alter table public.production_cuts add constraint production_cuts_seconds_check check (seconds between 4 and 30);
create or replace function public.agent_save_cuts(p_token text, p_episode uuid, p_version uuid, p_scene int, p_cuts jsonb) returns int
language plpgsql security definer set search_path = public as $$
declare v_dev uuid := public.nyx_agent_device(p_token); c jsonb; n int := 0; v_del int := 0; v_left int := 0;
begin
  if v_dev is null then raise exception 'invalid agent token'; end if;
  delete from public.production_cuts where episode_id = p_episode and scene_no = p_scene and status in ('designed','cancelled')
     and not exists (select 1 from public.production_takes t where t.cut_id = production_cuts.id);
  get diagnostics v_del = row_count;
  -- 이 씬의 컷이 모두 이미 만들어진(생성·승인된) 씬이면 새 설계를 섞지 않는다:
  -- 예전엔 '컷 다시 설계' 때 새 설계의 컷 수가 더 많으면 남는 번호(C05 등)만 덧붙어, 이미 만든 영상들 사이에 다른 설계의 컷이 끼었다(1화 2회차 시범).
  -- 바꿀 수 있는 컷(승인 전)이 하나라도 있었던 씬은 예전처럼 그 자리를 새 설계로 채운다.
  select count(*) into v_left from public.production_cuts where episode_id = p_episode and scene_no = p_scene and status <> 'cancelled';
  if v_left > 0 and v_del = 0 then
    perform public.nyx_log('감독', p_scene || '씬은 컷이 모두 이미 만들어져 새 설계를 넣지 않음(다시 만들려면 그 씬 컷을 빼고 다시 설계)', p_episode, v_dev);
    return 0;
  end if;
  for c in select * from jsonb_array_elements(p_cuts) loop
    if exists (select 1 from public.production_cuts where episode_id = p_episode and scene_no = p_scene and cut_no = (c->>'cut_no')::int) then
      continue;
    end if;
    insert into public.production_cuts (episode_id, script_version_id, scene_no, cut_no, code, scene_heading, seconds, summary, dialogue,
      emotion, expression_beats, prompt, reference_names, camera, director_note, review, resolution, est_usd,
      voice_lines, frame_first, frame_last, use_end_frame, continue_prev, staging, prompt_ko, shot_sheet)
    values (p_episode, p_version, p_scene, (c->>'cut_no')::int, c->>'code', c->>'scene_heading',
      least(30, greatest(4, coalesce((c->>'seconds')::int, 10))), c->>'summary', c->>'dialogue', c->>'emotion',
      coalesce(c->'expression_beats', '[]'), c->>'prompt',
      coalesce(array(select jsonb_array_elements_text(c->'reference_names')), '{}'), c->>'camera', c->>'director_note',
      c->'review', coalesce(c->>'resolution', '480p'), (c->>'est_usd')::numeric,
      coalesce(c->'voice_lines', '[]'), coalesce(c->'frame_first', '{}'), coalesce(c->'frame_last', '{}'),
      coalesce((c->>'use_end_frame')::boolean, false), coalesce((c->>'continue_prev')::boolean, false),
      case when jsonb_typeof(c->'staging') = 'object' then c->'staging' else '{}'::jsonb end, c->>'prompt_ko',
      case when jsonb_typeof(c->'sheet') = 'object' then c->'sheet' end);
    n := n + 1;
  end loop;
  insert into public.scene_packages (episode_id, scene_no, heading, plan)
  values (p_episode, p_scene, (select c2->>'scene_heading' from jsonb_array_elements(p_cuts) c2 limit 1),
          coalesce((select c2->'scene_plan' from jsonb_array_elements(p_cuts) c2 where jsonb_typeof(c2->'scene_plan') = 'object' limit 1), '{}'::jsonb))
  on conflict (episode_id, scene_no) do update set heading = coalesce(excluded.heading, scene_packages.heading),
    plan = case when excluded.plan <> '{}'::jsonb then excluded.plan else scene_packages.plan end, updated_at = now();
  perform public.nyx_log('감독', p_scene || '씬 컷 ' || n || '개 설계', p_episode, v_dev);
  return n;
end $$;
create or replace function public.agent_update_cut(p_token text, p_id uuid, p jsonb) returns void
language plpgsql security definer set search_path = public as $$
begin
  if public.nyx_agent_device(p_token) is null then raise exception 'invalid agent token'; end if;
  update public.production_cuts set
    status = coalesce(p->>'status', status), prompt = coalesce(p->>'prompt', prompt), review = coalesce(p->'review', review),
    director_note = coalesce(p->>'director_note', director_note), best_take_id = coalesce((p->>'best_take_id')::uuid, best_take_id),
    expression_beats = coalesce(p->'expression_beats', expression_beats), est_usd = coalesce((p->>'est_usd')::numeric, est_usd),
    reference_names = case when p ? 'reference_names' then array(select jsonb_array_elements_text(p->'reference_names')) else reference_names end,
    fix_request = case when p ? 'clear_fix' then null else coalesce(p->>'fix_request', fix_request) end,
    voice_lines = coalesce(p->'voice_lines', voice_lines), frame_first = coalesce(p->'frame_first', frame_first),
    frame_last = coalesce(p->'frame_last', frame_last), use_end_frame = coalesce((p->>'use_end_frame')::boolean, use_end_frame),
    continue_prev = coalesce((p->>'continue_prev')::boolean, continue_prev), prep_review = coalesce(p->'prep_review', prep_review),
    prep_status = coalesce(p->>'prep_status', prep_status),
    camera = coalesce(p->>'camera', camera), prompt_ko = case when p ? 'prompt_ko' then p->>'prompt_ko' else prompt_ko end, dialogue = case when p ? 'dialogue' then p->>'dialogue' else dialogue end,
    seconds = case when p ? 'seconds' then least(30, greatest(4, (p->>'seconds')::int)) else seconds end, summary = coalesce(p->>'summary', summary), emotion = coalesce(p->>'emotion', emotion),
    staging = case when jsonb_typeof(p->'staging') = 'object' then p->'staging' else staging end,
    shot_sheet = case when jsonb_typeof(p->'shot_sheet') = 'object' then p->'shot_sheet' else shot_sheet end,
    reviews = case when p ? 'reviews' then coalesce(reviews, '{}'::jsonb) || (p->'reviews') else reviews end
  where id = p_id;
end $$;
update public.app_settings set value = value || '{"method": "multishot"}'::jsonb where key = 'generation';
