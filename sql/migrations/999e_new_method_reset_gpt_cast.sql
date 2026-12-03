-- 대표 결정(2026-12-03): 다른 제작자 방식(멀티쇼트 생성·구조화 프롬프트·GPT 인물 시트)으로 교체.
-- 1) 지금까지의 제작(컷·테이크·씬 계획·편집·재제작 요청·제작 작업)과 인물 사진은 nyx_backup에 보관하고 대시보드에서는 안 보이게(지움).
--    남기는 것: 대본, 바이블 글(묘사·영어 프롬프트·목소리), 장소·소품·배경 사진, 연출 메모, 노래, 나레이션 보관함, 비용 기록, 저장소 파일(지우지 않음).
-- 2) GPT 인물 자동생성: 원래 인물(코어) → 그 사람의 단계 순서로 1장씩, 앞에서 적용된 같은 사람 사진을 참고로.
create schema if not exists nyx_backup;
revoke all on schema nyx_backup from public;
do $$
declare
  kinds text[] := array['director','prep_cut','generate','store','video_review','assemble','edit_command','upscale','cut_review','narration','song_analyze'];
  chars uuid[];
  n_cut int; n_task int; n_edit int; n_sp int; n_rr int; n_img int;
begin
  select coalesce(array_agg(id), '{}') into chars from public.bible_entries where category = 'character';
  create table if not exists nyx_backup.production_cuts_20261203 as select * from public.production_cuts;
  create table if not exists nyx_backup.production_takes_20261203 as select * from public.production_takes;
  create table if not exists nyx_backup.scene_packages_20261203 as select * from public.scene_packages;
  create table if not exists nyx_backup.edit_projects_20261203 as select * from public.edit_projects;
  create table if not exists nyx_backup.edit_renders_20261203 as select * from public.edit_renders;
  create table if not exists nyx_backup.continuity_logs_20261203 as select * from public.continuity_logs;
  create table if not exists nyx_backup.remake_requests_20261203 as select * from public.remake_requests;
  execute format('create table if not exists nyx_backup.pipeline_tasks_20261203 as select * from public.pipeline_tasks where kind = any(%L::text[]) or cut_id is not null or kind in (''photo_design'',''photo_set'',''coord_review'')', kinds);
  execute format('create table if not exists nyx_backup.bible_versions_chars_20261203 as select * from public.bible_versions where entry_id = any(%L::uuid[])', chars);
  execute format('create table if not exists nyx_backup.photo_designs_chars_20261203 as select * from public.photo_designs where entry_id = any(%L::uuid[])', chars);

  delete from public.pipeline_tasks where (kind = any(kinds) or cut_id is not null or take_id is not null) ;
  get diagnostics n_task = row_count;
  delete from public.pipeline_tasks where kind in ('photo_design','photo_set','coord_review') and status in ('queued','running');
  delete from public.remake_requests; get diagnostics n_rr = row_count;
  delete from public.edit_renders;
  delete from public.edit_projects; get diagnostics n_edit = row_count;
  delete from public.production_cuts; get diagnostics n_cut = row_count;
  delete from public.scene_packages; get diagnostics n_sp = row_count;
  delete from public.continuity_logs;

  -- 인물 사진: 지금 적용된 버전에서 사진·얼굴 고정 값만 비운다(글·목소리는 그대로)
  update public.bible_versions set image_paths = '{}', soul_id = null
   where entry_id = any(chars) and status = 'active' and coalesce(cardinality(image_paths), 0) > 0;
  get diagnostics n_img = row_count;
  update public.photo_designs set status = 'dismissed' where entry_id = any(chars) and status <> 'dismissed';

  update public.episodes e set status = case when exists (select 1 from public.script_versions s where s.episode_id = e.id and s.status = 'confirmed') then 'ready' else 'writing' end
   where e.status in ('in_production', 'review', 'approved', 'editing', 'done');
  raise notice '보관 후 숨김: 컷 % · 씬 계획 % · 작업 % · 편집 % · 재제작 요청 % · 인물 사진 비운 버전 %', n_cut, n_sp, n_task, n_edit, n_rr, n_img;
end $$;

-- GPT 인물 자동생성 사슬
alter table public.photo_designs add column if not exists cast_since timestamptz;

create or replace function public.agent_gpt_cast_next(p_token text, p_series uuid, p_since timestamptz) returns jsonb
language plpgsql security definer set search_path = public as $$
declare e record; v_id uuid; v_left int;
begin
  if public.nyx_agent_device(p_token) is null then raise exception 'invalid agent token'; end if;
  -- 이미 이 사슬에서 만드는 중이면 기다린다(한 번에 1명씩)
  if exists (select 1 from public.photo_designs d join public.bible_entries b on b.id = d.entry_id
              where b.series_id = p_series and d.cast_since = p_since and d.status in ('queued', 'ready')) then
    return jsonb_build_object('busy', true);
  end if;
  select b.id, b.name, coalesce(nullif(v.prompt_en, ''), v.description, b.summary, b.name) as prompt, (b.same_as is null) as is_root into e
    from public.bible_entries b join public.bible_versions v on v.entry_id = b.id and v.status = 'active'
   where b.series_id = p_series and b.category = 'character' and coalesce(b.photo_source, 'auto') <> 'upload'
     and coalesce(cardinality(v.image_paths), 0) = 0
     and not exists (select 1 from public.photo_designs d where d.entry_id = b.id and d.cast_since = p_since)
     -- 단계·동일인은 원래 인물(코어) 사진이 적용된 뒤에만
     and (b.same_as is null or exists (select 1 from public.bible_versions rv where rv.entry_id = b.same_as and rv.status = 'active' and coalesce(cardinality(rv.image_paths), 0) > 0)
          or exists (select 1 from public.photo_designs rd where rd.entry_id = b.same_as and rd.cast_since = p_since and rd.status in ('failed', 'dismissed')))
   order by (b.same_as is null) desc, b.same_as nulls first, b.stage nulls first, b.created_at
   limit 1;
  if e.id is null then
    select count(*) into v_left from public.bible_entries b join public.bible_versions v on v.entry_id = b.id and v.status = 'active'
     where b.series_id = p_series and b.category = 'character' and coalesce(cardinality(v.image_paths), 0) = 0 and coalesce(b.photo_source, 'auto') <> 'upload';
    return jsonb_build_object('done', true, 'left', v_left);
  end if;
  insert into public.photo_designs (entry_id, prompt, use_bible, model, auto_apply, cast_since)
  values (e.id, left(e.prompt, 1800), true, 'gpt', true, p_since) returning id into v_id;
  insert into public.pipeline_tasks (kind, series_id, payload) values ('photo_design', p_series, jsonb_build_object('design_id', v_id));
  return jsonb_build_object('design_id', v_id, 'name', e.name, 'root', e.is_root);
end $$;
revoke all on function public.agent_gpt_cast_next(text, uuid, timestamptz) from public;
grant execute on function public.agent_gpt_cast_next(text, uuid, timestamptz) to anon, authenticated;

-- 자동 다시 만들기도 같은 사슬(cast_since)을 잇는다
create or replace function public.agent_photo_redesign(p_token text, p_from uuid, p_prompt text) returns uuid
language plpgsql security definer set search_path = public as $$
declare v_id uuid; v_entry uuid; v_model text; v_auto boolean; v_since timestamptz;
begin
  if public.nyx_agent_device(p_token) is null then raise exception 'invalid agent token'; end if;
  select entry_id, model, auto_apply, cast_since into v_entry, v_model, v_auto, v_since from public.photo_designs where id = p_from;
  if v_entry is null then return null; end if;
  if exists (select 1 from public.photo_designs where id = p_from and auto_from is not null) then return null; end if;
  update public.photo_designs set status = 'dismissed' where id = p_from;
  insert into public.photo_designs (entry_id, prompt, use_bible, model, auto_from, auto_apply, cast_since)
  values (v_entry, left(p_prompt, 1800), false, v_model, p_from, coalesce(v_auto, false), v_since) returning id into v_id;
  insert into public.pipeline_tasks (kind, payload) values ('photo_design', jsonb_build_object('design_id', v_id));
  return v_id;
end $$;

-- 사진 요청 읽기: 같은 사람 사진에 그 사람의 영어 묘사(코어 추출용)를 함께
create or replace function public.agent_get_photo_design(p_token text, p_id uuid) returns jsonb
language plpgsql stable security definer set search_path = public as $$
begin
  if public.nyx_agent_device(p_token) is null then raise exception 'invalid agent token'; end if;
  return (select to_jsonb(d) || jsonb_build_object('entry_name', e.name, 'series_id', e.series_id, 'cur_version_id', bv.id,
                   'last_review', (select pd.review from public.photo_designs pd where pd.entry_id = e.id and pd.id <> d.id and pd.review is not null order by pd.created_at desc limit 1), 'category', e.category, 'summary', e.summary, 'series_title', s.title,
                   'description', bv.description, 'details', bv.details, 'images', coalesce(bv.image_paths, '{}'), 'cur_soul_id', bv.soul_id, 'prompt_en', bv.prompt_en,
                   'prompt_pending', exists (select 1 from public.pipeline_tasks t where t.kind = 'bible_prompt' and t.status in ('queued', 'running')
                                              and t.payload->>'entry_id' = e.id::text),
                   'generation', (select value from public.app_settings where key = 'generation'),
                   'stage', e.stage, 'change_note', e.change_note, 'same_as', e.same_as,
                   'kin', (select coalesce(jsonb_agg(jsonb_build_object('name', k.name, 'stage', k.stage, 'root', k.id = coalesce(e.same_as, e.id),
                                   'images', to_jsonb(kv.image_paths), 'prompt_en', coalesce(kv.prompt_en, kv.description)) order by (k.id = coalesce(e.same_as, e.id)) desc, k.stage nulls first, k.created_at), '[]')
                             from public.bible_entries k join public.bible_versions kv on kv.entry_id = k.id and kv.status = 'active'
                            where e.category = 'character' and k.id <> e.id and coalesce(cardinality(kv.image_paths), 0) > 0
                              and (k.id = coalesce(e.same_as, e.id) or k.same_as = coalesce(e.same_as, e.id))))
          from public.photo_designs d join public.bible_entries e on e.id = d.entry_id join public.series s on s.id = e.series_id
          left join public.bible_versions bv on bv.entry_id = e.id and bv.status = 'active'
          where d.id = p_id);
end $$;

alter table public.pipeline_tasks drop constraint if exists pipeline_tasks_kind_check;
alter table public.pipeline_tasks add constraint pipeline_tasks_kind_check
  check (kind in ('writers_room','director','prep_cut','generate','store','video_review','bgm','voice_design','voice_save','voice_cast',
                  'assemble','edit_command','photo_design','photo_set','bible_extract','photo_describe','bible_place','bible_prompt','api_check','bible_suggest','upscale',
                  'coord_review','cut_review','balance_check','narration','song_analyze','gpt_cast'));
