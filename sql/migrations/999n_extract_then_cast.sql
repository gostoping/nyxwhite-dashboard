-- 12/9 대표 결정: GPT 인물 자동생성을 눌렀는데 바이블에 인물이 없으면 "찾기까지 해 드릴까요?"
-- 대표가 '예'를 고르면 작가실이 대본에서 찾은 인물 수정안을 바로 적용하고(대표가 그 자리에서 허락한 것) 인물 사진 자동생성으로 이어 간다.
-- 적용하는 것: 이 시리즈 인물 중 적용본이 아직 없는 항목의 가장 최근 '대본 추출' 수정안만(대표가 직접 쓴 수정안·이미 적용된 인물은 건드리지 않음).
create or replace function public.agent_bible_apply_extracted_chars(p_token text, p_series uuid) returns int
language plpgsql security definer set search_path = public as $$
declare n int := 0; r record;
begin
  if public.nyx_agent_device(p_token) is null then raise exception 'invalid agent token'; end if;
  for r in
    select distinct on (b.id) v.id as vid
      from public.bible_entries b join public.bible_versions v on v.entry_id = b.id and v.status = 'proposed'
     where b.series_id = p_series and b.category = 'character'
       and (v.change_reason = '대본에서 필요 항목으로 추출' or v.change_reason like '[대본 추출]%')
       and not exists (select 1 from public.bible_versions a where a.entry_id = b.id and a.status = 'active')
     order by b.id, v.created_at desc
  loop
    update public.bible_versions set status = 'active', decided_at = now() where id = r.vid;
    n := n + 1;
  end loop;
  return n;
end $$;
revoke all on function public.agent_bible_apply_extracted_chars(text, uuid) from public;
grant execute on function public.agent_bible_apply_extracted_chars(text, uuid) to anon, authenticated;
