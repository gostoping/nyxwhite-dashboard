-- 바이블 자동생성 버튼을 분류별로(대표 요청 2026-12-18): 모두 · 인물 · 소품 · 장소/배경
-- 사슬(1장씩 이어 만들기)이 어느 분류만 만드는지 photo_designs.cast_cats에 적어 다음 순서로 넘긴다(null = 모두)
alter table public.photo_designs add column if not exists cast_cats text[];

create or replace function public.agent_gpt_cast_next(p_token text, p_series uuid, p_since timestamptz, p_cats text[]) returns jsonb
language plpgsql security definer set search_path = public as $$
declare e record; v_id uuid; v_left int;
begin
  if public.nyx_agent_device(p_token) is null then raise exception 'invalid agent token'; end if;
  if exists (select 1 from public.photo_designs d join public.bible_entries b on b.id = d.entry_id
              where b.series_id = p_series and d.cast_since = p_since and d.status in ('queued', 'ready')) then
    return jsonb_build_object('busy', true);
  end if;
  select b.id, b.name, b.category, coalesce(nullif(v.prompt_en, ''), v.description, b.summary, b.name) as prompt, (b.same_as is null) as is_root into e
    from public.bible_entries b join public.bible_versions v on v.entry_id = b.id and v.status = 'active'
   where b.series_id = p_series and coalesce(b.photo_source, 'auto') <> 'upload'
     and (b.category = 'character' or (b.category in ('prop', 'location', 'background') and b.essential))
     and (p_cats is null or b.category = any(p_cats))
     and coalesce(cardinality(v.image_paths), 0) = 0
     and not exists (select 1 from public.photo_designs d where d.entry_id = b.id and d.cast_since = p_since)
     and (b.category <> 'character' or b.same_as is null
          or exists (select 1 from public.bible_versions rv where rv.entry_id = b.same_as and rv.status = 'active' and coalesce(cardinality(rv.image_paths), 0) > 0)
          or exists (select 1 from public.photo_designs rd where rd.entry_id = b.same_as and rd.cast_since = p_since and rd.status in ('failed', 'dismissed')))
   order by (b.category = 'character') desc, (b.same_as is null) desc, b.same_as nulls first, b.stage nulls first, (b.category = 'prop') desc, b.created_at
   limit 1;
  if e.id is null then
    select count(*) into v_left from public.bible_entries b join public.bible_versions v on v.entry_id = b.id and v.status = 'active'
     where b.series_id = p_series and (b.category = 'character' or (b.category in ('prop', 'location', 'background') and b.essential))
       and (p_cats is null or b.category = any(p_cats))
       and coalesce(cardinality(v.image_paths), 0) = 0 and coalesce(b.photo_source, 'auto') <> 'upload';
    return jsonb_build_object('done', true, 'left', v_left);
  end if;
  insert into public.photo_designs (entry_id, prompt, use_bible, model, auto_apply, cast_since, cast_cats)
  values (e.id, left(e.prompt, 1800), true, 'gpt', true, p_since, p_cats) returning id into v_id;
  insert into public.pipeline_tasks (kind, series_id, payload) values ('photo_design', p_series, jsonb_build_object('design_id', v_id));
  return jsonb_build_object('design_id', v_id, 'name', e.name, 'root', e.is_root, 'category', e.category);
end $$;
revoke all on function public.agent_gpt_cast_next(text, uuid, timestamptz, text[]) from public;
grant execute on function public.agent_gpt_cast_next(text, uuid, timestamptz, text[]) to anon, authenticated;

-- 옛 에이전트(1.68.2 이하)가 부르는 3칸 함수는 '모두'로 그대로 동작
create or replace function public.agent_gpt_cast_next(p_token text, p_series uuid, p_since timestamptz) returns jsonb
language sql security definer set search_path = public as $$
  select public.agent_gpt_cast_next(p_token, p_series, p_since, null::text[]);
$$;
revoke all on function public.agent_gpt_cast_next(text, uuid, timestamptz) from public;
grant execute on function public.agent_gpt_cast_next(text, uuid, timestamptz) to anon, authenticated;
notify pgrst, 'reload schema';
