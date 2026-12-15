-- 대표 결정(12/15): 인물 외에 소품도 GPT 이미지로 기준 사진을 만들어 고정한다. 장소·배경은 대표가 카드에서 고른 것만(선택).
-- essential = 사진을 만들어 고정하는 항목. 인물·스타일·음악·소품·협찬은 늘, 장소·배경은 대표가 켠 것만.
create or replace function public.nyx_bible_essential_guard() returns trigger
language plpgsql as $$
begin
  if new.category in ('character', 'style', 'music', 'prop') or coalesce(new.origin, '') = 'sponsor' then
    new.essential := true;
  elsif new.category in ('location', 'background') then
    new.essential := tg_op = 'UPDATE' and coalesce(new.essential, false);   -- 새로 찾은 장소·배경은 묘사로, 대표가 '사진 만들기'를 켜면 사진
  else
    new.essential := coalesce(new.essential, true);
  end if;
  return new;
end $$;
drop trigger if exists nyx_bible_essential_guard on public.bible_entries;
create trigger nyx_bible_essential_guard before insert or update on public.bible_entries
  for each row execute function public.nyx_bible_essential_guard();
update public.bible_entries set essential = true where category = 'prop' and essential is distinct from true;

-- 소품·장소 묘사는 대본에서 찾으면 바로 적용(사진은 뒤이어 GPT로 만들어 붙인다). 협찬만 대표 확인.
create or replace function public.agent_bible_upsert(p_token text, p_series uuid, p_items jsonb) returns jsonb
language plpgsql security definer set search_path = public as $$
declare it jsonb; v_id uuid; v_ver uuid; n_new int := 0; n_prop int := 0; n_auto int := 0; v_cat text;
  v_root uuid; v_stage text; v_rootname text; v_eps int[];
begin
  if public.nyx_agent_device(p_token) is null then raise exception 'invalid agent token'; end if;
  for it in select * from jsonb_array_elements(coalesce(p_items, '[]')) loop
    v_cat := it->>'category';
    if v_cat not in ('character', 'location', 'background', 'prop', 'style', 'music') or coalesce(trim(it->>'name'), '') = '' then continue; end if;
    -- 인물 모습 단계(같은 사람의 겉모습 단계): same_as(원래 인물 이름) + stage(단계 코드)
    v_stage := nullif(trim(coalesce(it->>'stage', '')), ''); v_rootname := nullif(trim(coalesce(it->>'same_as', '')), ''); v_root := null;
    if v_cat <> 'character' or v_rootname is null or lower(v_rootname) = lower(trim(it->>'name')) then v_stage := null; v_rootname := null; end if;
    if v_rootname is not null then
      select id into v_root from public.bible_entries where series_id = p_series and category = 'character' and lower(name) = lower(v_rootname);
      if v_root is null then   -- 원래 인물이 아직 없으면 먼저 만든다(묘사는 다음 추출이나 대표가 채움)
        insert into public.bible_entries (series_id, category, name, summary, origin, appears, sort_order, essential)
        values (p_series, 'character', left(v_rootname, 80), '모습 단계가 있는 인물', 'script', '[]',
                (select coalesce(max(sort_order), 0) + 1 from public.bible_entries where series_id = p_series), true)
        returning id into v_root;
        n_new := n_new + 1;
      end if;
    end if;
    v_eps := (select array_agg(distinct (x->>'ep')::int order by (x->>'ep')::int) from jsonb_array_elements(coalesce(it->'appears', '[]')) x where (x->>'ep') ~ '^\d+$');
    select id into v_id from public.bible_entries where series_id = p_series and category = v_cat and lower(name) = lower(trim(it->>'name'));
    if v_id is null and v_stage is not null then   -- 예전 추출이 '린(A1)'·'린A1'처럼 만든 같은 단계가 있으면 그것을 쓴다
      select id into v_id from public.bible_entries where series_id = p_series and category = 'character'
        and (stage = v_stage and same_as = v_root or lower(replace(replace(replace(name, '(', ''), ')', ''), ' ', '')) = lower(v_rootname || v_stage)) limit 1;
    end if;
    if v_id is null then
      insert into public.bible_entries (series_id, category, name, summary, origin, appears, sort_order, essential)
      values (p_series, v_cat, left(trim(it->>'name'), 80), left(it->>'summary', 300), 'script', coalesce(it->'appears', '[]'),
              (select coalesce(max(sort_order), 0) + 1 from public.bible_entries where series_id = p_series),
              v_cat in ('character', 'style', 'music'))
      returning id into v_id;
      n_new := n_new + 1;
    else
      update public.bible_entries set appears = (select coalesce(jsonb_agg(distinct x), '[]') from jsonb_array_elements(appears || coalesce(it->'appears', '[]')) x)
       where id = v_id;
    end if;
    if v_stage is not null then   -- 단계 항목: 원래 인물과 잇고, 나오는 화를 모아 둔다(그 화의 감독에게만 보이게)
      update public.bible_entries set same_as = v_root, stage = v_stage,
             name = case when lower(name) = lower(trim(it->>'name')) then name else left(trim(it->>'name'), 80) end,
             apply_eps = (select array_agg(distinct x order by x) from unnest(coalesce(apply_eps, '{}') || coalesce(v_eps, '{}')) x)
       where id = v_id and v_id <> v_root;
    end if;
    -- 인물: 아직 적용 전이면 예전 추출이 올린 수정안을 이번 결과로 바꾼다(단계 구조로 다시 찾을 때 묵은 수정안이 남지 않게)
    if v_cat = 'character' and not exists (select 1 from public.bible_versions where entry_id = v_id and status = 'active')
       and coalesce(it->>'description', '') <> '' then
      delete from public.bible_versions where entry_id = v_id and status = 'proposed'
         and (change_reason = '대본에서 필요 항목으로 추출' or change_reason like '[대본 추출]%')
         and description is distinct from left(it->>'description', 2000);
    end if;
    -- 묘사가 비어 와도 수정안을 만든다(없으면 감독이 그 항목을 못 봄): 한 줄 설명 → 이름 순으로 채운다
    -- 다시 추천(force_proposal)이면 적용본이 있어도 새 수정안을 올린다(같은 내용 대기 중이면 생략)
    if (coalesce(it->>'force_proposal', '') = 'true'
        and not exists (select 1 from public.bible_versions where entry_id = v_id and status = 'proposed' and description = it->>'description'))
       or not exists (select 1 from public.bible_versions where entry_id = v_id and status in ('active', 'proposed')) then
      insert into public.bible_versions (entry_id, description, details, change_reason, status, proposed_by)
      values (v_id, left(coalesce(nullif(it->>'description', ''), nullif(it->>'summary', ''), it->>'name'), 2000), left(it->>'details', 2000),
              coalesce('[대본 추출] ' || nullif(it->>'reason', ''), '대본에서 필요 항목으로 추출'), 'proposed', '작가실(대본 추출)')
      returning id into v_ver;
      n_prop := n_prop + 1;
      -- 장소·소품·배경: 묘사(프롬프트)를 바로 바이블에 적용 — 소품·고른 장소의 사진은 GPT 사슬이 뒤이어 만든다(12/15)
      if v_cat in ('location', 'prop', 'background') and not exists (select 1 from public.bible_entries where id = v_id and origin = 'sponsor')
         and not exists (select 1 from public.bible_versions where entry_id = v_id and status = 'active') then
        update public.bible_versions set status = 'active', decided_at = now() where id = v_ver;
        n_auto := n_auto + 1;
      end if;
    end if;
  end loop;
  return jsonb_build_object('new_entries', n_new, 'proposals', n_prop, 'auto_applied', n_auto);
end $$;

-- GPT 사슬: 인물(코어 → 단계)을 먼저, 그다음 소품·사진을 켠 장소·배경을 하나씩
create or replace function public.agent_gpt_cast_next(p_token text, p_series uuid, p_since timestamptz) returns jsonb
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
       and coalesce(cardinality(v.image_paths), 0) = 0 and coalesce(b.photo_source, 'auto') <> 'upload';
    return jsonb_build_object('done', true, 'left', v_left);
  end if;
  insert into public.photo_designs (entry_id, prompt, use_bible, model, auto_apply, cast_since)
  values (e.id, left(e.prompt, 1800), true, 'gpt', true, p_since) returning id into v_id;
  insert into public.pipeline_tasks (kind, series_id, payload) values ('photo_design', p_series, jsonb_build_object('design_id', v_id));
  return jsonb_build_object('design_id', v_id, 'name', e.name, 'root', e.is_root, 'category', e.category);
end $$;
revoke all on function public.agent_gpt_cast_next(text, uuid, timestamptz) from public;
grant execute on function public.agent_gpt_cast_next(text, uuid, timestamptz) to anon, authenticated;
notify pgrst, 'reload schema';
