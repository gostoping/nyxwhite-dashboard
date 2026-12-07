-- 대표 결정(12/7): ① 시리즈별 말투 규칙(《한국왔더니 아이돌?!》만) ② 한 화 목표 길이(기본 2분)를 지키며 늘어지지 않게 —
-- 작가실이 20화 흐름을 읽고 늘어지는 씬을 '늘어짐 주의'로 고친 안을 낸다(수동: 대표가 반영/그대로, 자동: 바로 반영) ③ 감동적인 말은 내레이션

alter table public.series add column if not exists target_seconds int not null default 120;
alter table public.series add column if not exists speech_rules text;
alter table public.series add column if not exists arc_summary text;
alter table public.series add column if not exists arc_at timestamptz;

update public.series set speech_rules = $r$[이 시리즈 말투 — 대표 지정]
- 말에 장난기가 있다: 짧게 던지고 바로 받아치는 주고받기, 놀리듯 되묻기, 말끝을 늘이거나 툭 끊기. 진지한 장면 앞뒤에도 가벼운 한마디로 숨을 돌린다.
- 목소리의 높낮이가 분명하다: 대사마다 억양이 살아 있게(올라가며 놀림, 툭 떨어뜨리며, 끝을 끌며, 갑자기 커졌다 작아지기). 밋밋한 낭독 금지.
- 감동적인 말(속마음·고백·다짐·회상)은 내레이션으로 많이 쓴다: 화면 속 입은 움직이지 않고 얼굴·뒷모습·손·풍경 위로 목소리가 흐른다.
- 인물마다 장난의 결이 다르다(린: 당돌하게 되받기, 탄: 무심한 척 놀리기 — 바이블 인물 묘사를 따른다).$r$
where title like '한국%아이돌%' and speech_rules is null;

alter table public.story_proposals drop constraint if exists story_proposals_kind_check;
alter table public.story_proposals add constraint story_proposals_kind_check
  check (kind in ('add_scene','remove_scene','reorder','event_timing','reveal','relationship','setting','ending','other','pacing'));
alter table public.story_proposals add column if not exists auto_applied boolean not null default false;

-- 에이전트: 시리즈 설정·20화 대본 읽기·흐름 요약 저장
create or replace function public.agent_series_extra(p_token text, p_series uuid) returns jsonb
language plpgsql stable security definer set search_path = public as $$
begin
  if public.nyx_agent_device(p_token) is null then raise exception 'invalid agent token'; end if;
  return (select jsonb_build_object('id', id, 'title', title, 'target_seconds', target_seconds, 'speech_rules', speech_rules,
                                    'arc_summary', arc_summary, 'arc_at', arc_at) from public.series where id = p_series);
end $$;
create or replace function public.agent_series_scripts(p_token text, p_series uuid) returns jsonb
language plpgsql stable security definer set search_path = public as $$
begin
  if public.nyx_agent_device(p_token) is null then raise exception 'invalid agent token'; end if;
  return (select coalesce(jsonb_agg(jsonb_build_object('number', e.number, 'title', e.title,
            'content', (select v.content from public.script_versions v where v.episode_id = e.id
                        order by (v.status = 'confirmed') desc, v.version_no desc nulls last, v.created_at desc limit 1)) order by e.number), '[]')
          from public.episodes e where e.series_id = p_series);
end $$;
create or replace function public.agent_series_set_arc(p_token text, p_series uuid, p_text text) returns void
language plpgsql security definer set search_path = public as $$
begin
  if public.nyx_agent_device(p_token) is null then raise exception 'invalid agent token'; end if;
  update public.series set arc_summary = p_text, arc_at = now() where id = p_series;
end $$;
-- 늘어짐 주의: 자동 반영 기록(대본 탭에 '자동 반영'으로 보이게)
create or replace function public.agent_add_pacing(p_token text, p jsonb) returns uuid
language plpgsql security definer set search_path = public as $$
declare v_id uuid;
begin
  if public.nyx_agent_device(p_token) is null then raise exception 'invalid agent token'; end if;
  insert into public.story_proposals (episode_id, script_version_id, scene_no, kind, current_text, proposed_text, reason, impact, status, auto_applied, decided_at)
  values ((p->>'episode_id')::uuid, (p->>'script_version_id')::uuid, (p->>'scene_no')::int, 'pacing', p->>'current_text', p->>'proposed_text',
          coalesce(p->>'reason', '늘어짐 주의'), p->>'impact', case when (p->>'auto')::boolean then 'applied' else 'proposed' end,
          coalesce((p->>'auto')::boolean, false), case when (p->>'auto')::boolean then now() end)
  returning id into v_id;
  return v_id;
end $$;

-- 자동 실행: 대본이 바뀐 씬 다시 설계(예전 생성은 보관)
create or replace function public.agent_auto_redesign(p_token text, p_run uuid, p_episode uuid, p_scenes int[]) returns int
language plpgsql security definer set search_path = public as $$
declare v_base int; n int;
begin
  if public.nyx_agent_device(p_token) is null then raise exception 'invalid agent token'; end if;
  if not exists (select 1 from public.auto_runs where id = p_run and status = 'running' and p_episode = any(episode_ids)) then raise exception '자동 실행이 진행 중이 아닙니다'; end if;
  if coalesce(array_length(p_scenes, 1), 0) = 0 then return 0; end if;
  select (coalesce(max(cut_no), 0) / 100 + 1) * 100 into v_base from public.production_cuts where episode_id = p_episode and scene_no = any(p_scenes);
  update public.production_cuts set status = 'cancelled', cut_no = cut_no + v_base, updated_at = now()
   where episode_id = p_episode and scene_no = any(p_scenes) and status not in ('cancelled', 'approved', 'generating');
  get diagnostics n = row_count;
  delete from public.production_cuts c where episode_id = p_episode and scene_no = any(p_scenes) and status = 'cancelled'
     and not exists (select 1 from public.production_takes t where t.cut_id = c.id);
  return n;
end $$;

-- 자동 실행: 내레이션 줄 만들기(편집 탭 내레이션 보관함과 같은 표)
create or replace function public.agent_auto_narration(p_token text, p_episode uuid, p_items jsonb) returns jsonb
language plpgsql security definer set search_path = public as $$
declare r jsonb := '[]'::jsonb; x jsonb; v_id uuid;
begin
  if public.nyx_agent_device(p_token) is null then raise exception 'invalid agent token'; end if;
  for x in select * from jsonb_array_elements(coalesce(p_items, '[]')) loop
    insert into public.narration_clips (episode_id, speaker, text, emotion, status) values (p_episode, x->>'speaker', x->>'text', nullif(x->>'emotion', ''), 'making')
    returning id into v_id;
    r := r || jsonb_build_array(v_id);
  end loop;
  return r;
end $$;

-- 자동 실행 상태·확정: '늘어짐 주의'는 흐름 변경 제안이 아니라 멈추지 않는다
create or replace function public.agent_auto_confirm(p_token text, p_run uuid, p_id uuid) returns int
language plpgsql security definer set search_path = public as $$
declare v_ep uuid; v_no int;
begin
  if public.nyx_agent_device(p_token) is null then raise exception 'invalid agent token'; end if;
  if not exists (select 1 from public.auto_runs where id = p_run and status = 'running') then raise exception '자동 실행이 진행 중이 아닙니다'; end if;
  select episode_id into v_ep from public.script_versions where id = p_id and status = 'draft';
  if v_ep is null then raise exception '초안이 아닙니다'; end if;
  if not exists (select 1 from public.auto_runs where id = p_run and v_ep = any(episode_ids)) then raise exception '이 자동 실행의 화가 아닙니다'; end if;
  if exists (select 1 from public.story_proposals where episode_id = v_ep and status = 'proposed' and kind <> 'pacing') then raise exception '흐름 변경 제안이 남아 있습니다'; end if;
  select coalesce(max(version_no), 0) + 1 into v_no from public.script_versions where episode_id = v_ep;
  update public.script_versions set status = 'superseded' where episode_id = v_ep and status = 'confirmed';
  update public.script_versions set status = 'confirmed', version_no = v_no, confirmed_at = now(), change_summary = '자동 실행에서 확정' where id = p_id;
  return v_no;
end $$;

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
    'proposals', (select count(*) from public.story_proposals where episode_id = p_episode and status = 'proposed' and kind <> 'pacing'),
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

do $$ declare f text; begin
  foreach f in array array['agent_series_extra(text, uuid)', 'agent_series_scripts(text, uuid)', 'agent_series_set_arc(text, uuid, text)', 'agent_add_pacing(text, jsonb)',
                           'agent_auto_redesign(text, uuid, uuid, int[])', 'agent_auto_narration(text, uuid, jsonb)', 'agent_auto_confirm(text, uuid, uuid)'] loop
    execute format('revoke all on function public.%s from public', f);
    execute format('grant execute on function public.%s to anon, authenticated', f);
  end loop;
end $$;
