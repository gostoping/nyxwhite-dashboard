-- GPT 연결(대표 결정 12/3): 인물 얼굴·체형 3칸 시트를 GPT Image(OpenAI)로 만든다. OpenAI API 키를 받을 수 있게.
create or replace function public.nyx_allowed_secret(p_name text) returns boolean language sql immutable as $$
  select p_name in ('anthropic_api_key', 'higgsfield_key_id', 'higgsfield_key_secret', 'elevenlabs_api_key', 'openai_api_key');
$$;
