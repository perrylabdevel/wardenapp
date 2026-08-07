-- MVSU Banner Student Email API (ORDS)
--
-- Purpose
--   Expose one narrowly-scoped, OAuth-protected POST operation that previews or
--   updates one student's institutional email address in Banner.
--
-- IMPORTANT
--   1. Run this in a dedicated REST-enabled integration schema, not BANINST1.
--   2. Do not replace the adapter stub with direct GOREMAL DML unless Ellucian
--      explicitly supports that method for MVSU's Banner release and local rules.
--   3. The DBA must implement MVSU_BANNER_EMAIL_IMPL using the delivered Banner
--      Integration API / BPAPI / institution-approved package.
--   4. Deploy and validate in TEST before PROD.
--
-- Target endpoint after ORDS deployment:
--   POST /ords/<schema-alias>/banner/student-email
--
-- This script assumes Oracle Database 12.2+ (JSON_OBJECT_T) and ORDS 18.3+.

set define off
set serveroutput on
whenever sqlerror exit sql.sqlcode rollback

--------------------------------------------------------------------------------
-- 1. Configuration whitelist
--------------------------------------------------------------------------------

create table mvsu_banner_email_cfg (
    email_type_code varchar2(10 char)  not null,
    allowed_domain varchar2(255 char) not null,
    enabled        char(1 char) default 'Y' not null,
    created_at     timestamp with time zone default systimestamp not null,
    constraint mvsu_banner_email_cfg_pk
        primary key (email_type_code, allowed_domain),
    constraint mvsu_banner_email_cfg_enabled_ck
        check (enabled in ('Y', 'N')),
    constraint mvsu_banner_email_cfg_domain_ck
        check (allowed_domain = lower(allowed_domain))
);

comment on table mvsu_banner_email_cfg is
    'Approved Banner email type/domain combinations for the Argos student email API.';

-- DBA ACTION REQUIRED: confirm the actual Banner email type code before enabling.
-- Examples only; uncomment and replace <EMAIL_TYPE> after confirmation:
-- insert into mvsu_banner_email_cfg(email_type_code, allowed_domain)
-- values ('<EMAIL_TYPE>', 'mvsu.edu');
-- insert into mvsu_banner_email_cfg(email_type_code, allowed_domain)
-- values ('<EMAIL_TYPE>', 'students.mvsu.edu');
-- commit;

--------------------------------------------------------------------------------
-- 2. Idempotency and audit table
--------------------------------------------------------------------------------

create table mvsu_banner_email_req (
    request_id           varchar2(64 char)   not null,
    payload_hash         varchar2(64 char)   not null,
    student_id           varchar2(20 char)   not null,
    email_address        varchar2(254 char)  not null,
    email_type_code      varchar2(10 char)   not null,
    dry_run              char(1 char)        not null,
    requested_by         varchar2(128 char),
    source_system        varchar2(64 char),
    authenticated_client varchar2(255 char),
    pidm                 number,
    old_email            varchar2(254 char),
    new_email            varchar2(254 char),
    result_status        varchar2(30 char)   not null,
    http_status          number(3),
    result_message       varchar2(2000 char),
    response_json        clob,
    created_at           timestamp with time zone default systimestamp not null,
    completed_at         timestamp with time zone,
    constraint mvsu_banner_email_req_pk primary key (request_id),
    constraint mvsu_banner_email_req_dry_ck check (dry_run in ('Y', 'N')),
    constraint mvsu_banner_email_req_json_ck check (response_json is json)
);

create index mvsu_banner_email_req_sid_ix
    on mvsu_banner_email_req(student_id, created_at);

comment on table mvsu_banner_email_req is
    'Idempotency and audit history for ORDS Banner student email requests.';

--------------------------------------------------------------------------------
-- 3. Institution-specific Banner adapter
--------------------------------------------------------------------------------

create or replace package mvsu_banner_email_impl authid definer as
    /*
      DBA IMPLEMENTATION CONTRACT

      LOOKUP_CURRENT_EMAIL must:
        - Resolve p_student_id through the institution-supported Banner identity API.
        - Return the active person's PIDM.
        - Return the current active email for p_email_type_code, or NULL when the
          person exists but no active row exists for that type.
        - Raise -20004 when no active Banner person is found.

      APPLY_STUDENT_EMAIL must:
        - Use the institution-supported Banner API/BPAPI/package.
        - Update or insert the active email for p_email_type_code.
        - Apply all Banner validation, activity-date, user/audit and preferred-email
          rules required by MVSU.
        - Not commit. The wrapper package owns COMMIT/ROLLBACK unless the delivered
          Banner API explicitly documents different transaction behavior.
    */
    procedure lookup_current_email(
        p_student_id      in  varchar2,
        p_email_type_code in  varchar2,
        o_pidm            out number,
        o_current_email   out varchar2
    );

    procedure apply_student_email(
        p_pidm            in number,
        p_student_id      in varchar2,
        p_email_type_code in varchar2,
        p_email_address   in varchar2,
        p_requested_by    in varchar2
    );
end mvsu_banner_email_impl;
/

create or replace package body mvsu_banner_email_impl as
    procedure lookup_current_email(
        p_student_id      in  varchar2,
        p_email_type_code in  varchar2,
        o_pidm            out number,
        o_current_email   out varchar2
    ) is
    begin
        raise_application_error(
            -20050,
            'MVSU_BANNER_EMAIL_IMPL is not configured. DBA must connect the approved Banner API.'
        );
    end lookup_current_email;

    procedure apply_student_email(
        p_pidm            in number,
        p_student_id      in varchar2,
        p_email_type_code in varchar2,
        p_email_address   in varchar2,
        p_requested_by    in varchar2
    ) is
    begin
        raise_application_error(
            -20050,
            'MVSU_BANNER_EMAIL_IMPL is not configured. DBA must connect the approved Banner API.'
        );
    end apply_student_email;
end mvsu_banner_email_impl;
/

--------------------------------------------------------------------------------
-- 4. Stable API wrapper: validation, idempotency, auditing, and transaction control
--------------------------------------------------------------------------------

create or replace package mvsu_banner_email_api authid definer as
    procedure process(
        p_student_id           in  varchar2,
        p_email_address        in  varchar2,
        p_email_type_code      in  varchar2,
        p_dry_run              in  boolean,
        p_requested_by         in  varchar2,
        p_request_id           in  varchar2,
        p_source_system        in  varchar2,
        p_authenticated_client in  varchar2,
        o_http_status          out number,
        o_response_json        out clob
    );
end mvsu_banner_email_api;
/

create or replace package body mvsu_banner_email_api as
    c_bad_request       constant pls_integer := -20001;
    c_not_found         constant pls_integer := -20004;
    c_conflict          constant pls_integer := -20009;
    c_not_configured    constant pls_integer := -20050;

    function clean_text(p_value varchar2, p_max_length pls_integer) return varchar2 is
    begin
        return substr(trim(p_value), 1, p_max_length);
    end;

    function canonical_hash(
        p_student_id      varchar2,
        p_email_address   varchar2,
        p_email_type_code varchar2,
        p_dry_run         boolean,
        p_requested_by    varchar2,
        p_source_system   varchar2
    ) return varchar2 is
        l_text varchar2(4000);
    begin
        l_text := upper(trim(p_student_id)) || chr(31)
               || lower(trim(p_email_address)) || chr(31)
               || upper(trim(p_email_type_code)) || chr(31)
               || case when p_dry_run then 'Y' else 'N' end || chr(31)
               || lower(trim(p_requested_by)) || chr(31)
               || lower(trim(p_source_system));
        return lower(rawtohex(standard_hash(l_text, 'SHA256')));
    end;

    function response_json(
        p_status       varchar2,
        p_student_id   varchar2,
        p_pidm         number,
        p_old_email    varchar2,
        p_new_email    varchar2,
        p_email_type   varchar2,
        p_changed      boolean,
        p_request_id   varchar2,
        p_message      varchar2
    ) return clob is
        l_json json_object_t := json_object_t();
    begin
        l_json.put('status', p_status);
        l_json.put('student_id', p_student_id);
        if p_pidm is null then
            l_json.put_null('pidm');
        else
            l_json.put('pidm', p_pidm);
        end if;
        if p_old_email is null then
            l_json.put_null('old_email');
        else
            l_json.put('old_email', p_old_email);
        end if;
        l_json.put('new_email', p_new_email);
        l_json.put('email_address', p_new_email);
        l_json.put('email_type', p_email_type);
        l_json.put('changed', p_changed);
        l_json.put('request_id', p_request_id);
        l_json.put('message', p_message);
        return l_json.to_clob();
    end;

    procedure log_failure(
        p_request_id           varchar2,
        p_payload_hash         varchar2,
        p_student_id           varchar2,
        p_email_address        varchar2,
        p_email_type_code      varchar2,
        p_dry_run              boolean,
        p_requested_by         varchar2,
        p_source_system        varchar2,
        p_authenticated_client varchar2,
        p_http_status          number,
        p_message              varchar2,
        p_response_json        clob
    ) is
        pragma autonomous_transaction;
    begin
        merge into mvsu_banner_email_req target
        using (select p_request_id request_id from dual) source
           on (target.request_id = source.request_id)
        when matched then update set
            target.result_status = 'FAILED',
            target.http_status = p_http_status,
            target.result_message = substr(p_message, 1, 2000),
            target.response_json = p_response_json,
            target.completed_at = systimestamp
        when not matched then insert (
            request_id, payload_hash, student_id, email_address,
            email_type_code, dry_run, requested_by, source_system,
            authenticated_client, result_status, http_status,
            result_message, response_json, completed_at
        ) values (
            p_request_id, p_payload_hash, p_student_id, p_email_address,
            p_email_type_code, case when p_dry_run then 'Y' else 'N' end,
            p_requested_by, p_source_system, p_authenticated_client,
            'FAILED', p_http_status, substr(p_message, 1, 2000),
            p_response_json, systimestamp
        );
        commit;
    exception
        when others then
            rollback;
    end log_failure;

    procedure validate_request(
        p_student_id      varchar2,
        p_email_address   varchar2,
        p_email_type_code varchar2,
        p_request_id      varchar2
    ) is
        l_domain varchar2(255);
        l_count  pls_integer;
    begin
        if p_request_id is null or length(p_request_id) > 64 then
            raise_application_error(c_bad_request, 'request_id is required and must be 64 characters or fewer.');
        end if;

        if not regexp_like(p_student_id, '^[A-Z0-9-]{3,20}$') then
            raise_application_error(c_bad_request, 'student_id format is invalid.');
        end if;

        if length(p_email_address) > 254
           or not regexp_like(
               p_email_address,
               '^[A-Za-z0-9.!#$%&''*+/=?^_`{|}~-]+@([A-Za-z0-9-]+\.)+[A-Za-z]{2,63}$'
           ) then
            raise_application_error(c_bad_request, 'email_address format is invalid.');
        end if;

        if p_email_type_code is null or length(p_email_type_code) > 10 then
            raise_application_error(c_bad_request, 'email_type is required and must be 10 characters or fewer.');
        end if;

        l_domain := lower(substr(p_email_address, instr(p_email_address, '@', -1) + 1));
        select count(*)
          into l_count
          from mvsu_banner_email_cfg
         where email_type_code = p_email_type_code
           and allowed_domain = l_domain
           and enabled = 'Y';

        if l_count = 0 then
            raise_application_error(
                c_bad_request,
                'The email type/domain combination is not enabled for this API.'
            );
        end if;
    end validate_request;

    procedure process(
        p_student_id           in  varchar2,
        p_email_address        in  varchar2,
        p_email_type_code      in  varchar2,
        p_dry_run              in  boolean,
        p_requested_by         in  varchar2,
        p_request_id           in  varchar2,
        p_source_system        in  varchar2,
        p_authenticated_client in  varchar2,
        o_http_status          out number,
        o_response_json        out clob
    ) is
        l_student_id      varchar2(20)  := upper(clean_text(p_student_id, 20));
        l_email_address   varchar2(254) := lower(clean_text(p_email_address, 254));
        l_email_type      varchar2(10)  := upper(clean_text(p_email_type_code, 10));
        l_requested_by    varchar2(128) := clean_text(p_requested_by, 128);
        l_request_id      varchar2(64)  := clean_text(p_request_id, 64);
        l_source_system   varchar2(64)  := clean_text(p_source_system, 64);
        l_auth_client     varchar2(255) := clean_text(p_authenticated_client, 255);
        l_payload_hash    varchar2(64);
        l_existing_hash   varchar2(64);
        l_existing_status varchar2(30);
        l_existing_http   number;
        l_existing_json   clob;
        l_pidm            number;
        l_old_email       varchar2(254);
        l_changed         boolean := false;
        l_status          varchar2(30);
        l_message         varchar2(2000);
    begin
        l_payload_hash := canonical_hash(
            l_student_id,
            l_email_address,
            l_email_type,
            p_dry_run,
            l_requested_by,
            l_source_system
        );

        begin
            select payload_hash, result_status, http_status, response_json
              into l_existing_hash, l_existing_status, l_existing_http, l_existing_json
              from mvsu_banner_email_req
             where request_id = l_request_id;

            if l_existing_hash <> l_payload_hash then
                raise_application_error(
                    c_conflict,
                    'request_id was already used with a different payload.'
                );
            end if;

            if l_existing_status = 'PROCESSING' then
                raise_application_error(c_conflict, 'The request is already being processed.');
            end if;

            o_http_status := nvl(l_existing_http, 200);
            o_response_json := l_existing_json;
            return;
        exception
            when no_data_found then null;
        end;

        validate_request(l_student_id, l_email_address, l_email_type, l_request_id);

        begin
            insert into mvsu_banner_email_req (
                request_id, payload_hash, student_id, email_address,
                email_type_code, dry_run, requested_by, source_system,
                authenticated_client, result_status
            ) values (
                l_request_id, l_payload_hash, l_student_id, l_email_address,
                l_email_type, case when p_dry_run then 'Y' else 'N' end,
                l_requested_by, l_source_system, l_auth_client, 'PROCESSING'
            );
        exception
            when dup_val_on_index then
                raise_application_error(c_conflict, 'The request_id is already in use.');
        end;

        mvsu_banner_email_impl.lookup_current_email(
            p_student_id      => l_student_id,
            p_email_type_code => l_email_type,
            o_pidm            => l_pidm,
            o_current_email   => l_old_email
        );

        if l_pidm is null then
            raise_application_error(c_not_found, 'No active Banner person was found for student_id.');
        end if;

        l_changed := nvl(lower(trim(l_old_email)), chr(0)) <> lower(l_email_address);

        if not l_changed then
            l_status := 'NO_CHANGE';
            l_message := 'Banner already contains this email address for the requested type.';
        elsif p_dry_run then
            l_status := 'DRY_RUN';
            l_message := 'Validation succeeded; no Banner data was changed.';
        else
            mvsu_banner_email_impl.apply_student_email(
                p_pidm            => l_pidm,
                p_student_id      => l_student_id,
                p_email_type_code => l_email_type,
                p_email_address   => l_email_address,
                p_requested_by    => l_requested_by
            );
            l_status := 'UPDATED';
            l_message := 'Banner student email was updated.';
        end if;

        o_http_status := 200;
        o_response_json := response_json(
            p_status     => l_status,
            p_student_id => l_student_id,
            p_pidm       => l_pidm,
            p_old_email  => l_old_email,
            p_new_email  => l_email_address,
            p_email_type => l_email_type,
            p_changed    => l_changed,
            p_request_id => l_request_id,
            p_message    => l_message
        );

        update mvsu_banner_email_req
           set pidm = l_pidm,
               old_email = l_old_email,
               new_email = l_email_address,
               result_status = l_status,
               http_status = o_http_status,
               result_message = l_message,
               response_json = o_response_json,
               completed_at = systimestamp
         where request_id = l_request_id;

        commit;
    exception
        when others then
            declare
                l_code        pls_integer := sqlcode;
                l_raw_message varchar2(2000) := sqlerrm;
                l_http_status number;
                l_error_json  clob;
                l_error       json_object_t := json_object_t();
            begin
                rollback;
                l_http_status := case l_code
                    when c_bad_request    then 400
                    when c_not_found      then 404
                    when c_conflict       then 409
                    when c_not_configured then 503
                    else 500
                end;

                l_error.put('status', 'ERROR');
                l_error.put('student_id', l_student_id);
                l_error.put('email_address', l_email_address);
                l_error.put('email_type', l_email_type);
                l_error.put('changed', false);
                l_error.put('request_id', l_request_id);
                l_error.put('message', regexp_replace(l_raw_message, '^ORA-[0-9]+: *', ''));
                l_error_json := l_error.to_clob();

                if l_request_id is not null and l_code <> c_conflict then
                    log_failure(
                        p_request_id           => l_request_id,
                        p_payload_hash         => l_payload_hash,
                        p_student_id           => l_student_id,
                        p_email_address        => l_email_address,
                        p_email_type_code      => l_email_type,
                        p_dry_run              => p_dry_run,
                        p_requested_by         => l_requested_by,
                        p_source_system        => l_source_system,
                        p_authenticated_client => l_auth_client,
                        p_http_status          => l_http_status,
                        p_message              => l_raw_message,
                        p_response_json        => l_error_json
                    );
                end if;

                o_http_status := l_http_status;
                o_response_json := l_error_json;
            end;
    end process;
end mvsu_banner_email_api;
/

show errors package mvsu_banner_email_impl
show errors package body mvsu_banner_email_impl
show errors package mvsu_banner_email_api
show errors package body mvsu_banner_email_api

--------------------------------------------------------------------------------
-- 5. ORDS module and OAuth-protected privilege
--------------------------------------------------------------------------------

begin
    ords.enable_schema(
        p_enabled             => true,
        p_schema              => user,
        p_url_mapping_type    => 'BASE_PATH',
        p_url_mapping_pattern => lower(user),
        p_auto_rest_auth      => false
    );

    ords.define_module(
        p_module_name    => 'mvsu.banner.student_email',
        p_base_path      => '/banner/',
        p_items_per_page => 0,
        p_status         => 'PUBLISHED',
        p_comments       => 'Narrow API for Argos student email preview/update.'
    );

    ords.define_template(
        p_module_name => 'mvsu.banner.student_email',
        p_pattern     => 'student-email',
        p_comments    => 'Preview or update one institutional student email.'
    );

    ords.define_handler(
        p_module_name   => 'mvsu.banner.student_email',
        p_pattern       => 'student-email',
        p_method        => 'POST',
        p_source_type   => ords.source_type_plsql,
        p_mimes_allowed => 'application/json',
        p_comments      => 'OAuth-protected Banner email update handler.',
        p_source        => q'~
declare
    l_body               clob := :body_text;
    l_json               json_object_t;
    l_response           clob;
    l_http_status        number;
    l_student_id         varchar2(20);
    l_email_address      varchar2(254);
    l_email_type         varchar2(10);
    l_dry_run            boolean := true;
    l_requested_by       varchar2(128);
    l_request_id         varchar2(64);
    l_source_system      varchar2(64);
    l_header_request_id  varchar2(64) := :idempotency_key;

    function json_string(p_name varchar2, p_default varchar2 := null) return varchar2 is
    begin
        if l_json.has(p_name) and not l_json.get(p_name).is_null then
            return l_json.get_string(p_name);
        end if;
        return p_default;
    end;

    procedure emit_json(p_status number, p_json clob) is
    begin
        :status_code := p_status;
        owa_util.mime_header('application/json; charset=utf-8', false);
        htp.p('Cache-Control: no-store');
        owa_util.http_header_close;
        htp.prn(dbms_lob.substr(p_json, 32767, 1));
    end;
begin
    l_json := json_object_t.parse(l_body);
    l_student_id := json_string('student_id');
    l_email_address := json_string('email_address');
    l_email_type := json_string('email_type');
    l_requested_by := json_string('requested_by');
    l_request_id := json_string('request_id');
    l_source_system := json_string('source', 'argos-ad-importer');

    if l_json.has('dry_run') and not l_json.get('dry_run').is_null then
        l_dry_run := l_json.get_boolean('dry_run');
    end if;

    if l_header_request_id is null then
        raise_application_error(-20001, 'Idempotency-Key header is required.');
    end if;
    if l_request_id is null or l_request_id <> l_header_request_id then
        raise_application_error(-20001, 'Idempotency-Key must match request_id.');
    end if;

    mvsu_banner_email_api.process(
        p_student_id           => l_student_id,
        p_email_address        => l_email_address,
        p_email_type_code      => l_email_type,
        p_dry_run              => l_dry_run,
        p_requested_by         => l_requested_by,
        p_request_id           => l_request_id,
        p_source_system        => l_source_system,
        p_authenticated_client => :current_user,
        o_http_status          => l_http_status,
        o_response_json        => l_response
    );

    emit_json(l_http_status, l_response);
exception
    when others then
        declare
            l_error       json_object_t := json_object_t();
            l_status      number := case sqlcode when -20001 then 400 else 500 end;
            l_error_clob  clob;
        begin
            l_error.put('status', 'ERROR');
            l_error.put('changed', false);
            l_error.put('message', regexp_replace(sqlerrm, '^ORA-[0-9]+: *', ''));
            l_error_clob := l_error.to_clob();
            emit_json(l_status, l_error_clob);
        end;
end;
~'
    );

    ords.define_parameter(
        p_module_name        => 'mvsu.banner.student_email',
        p_pattern            => 'student-email',
        p_method             => 'POST',
        p_name               => 'Idempotency-Key',
        p_bind_variable_name => 'idempotency_key',
        p_source_type        => 'HEADER',
        p_param_type         => 'STRING',
        p_access_method      => 'IN',
        p_comments           => 'Must equal request_id in the JSON body.'
    );

    commit;
end;
/

-- Protect the entire module with an ORDS role and privilege.
declare
    l_roles    owa.vc_arr;
    l_patterns owa.vc_arr;
    l_modules  owa.vc_arr;
begin
    l_roles(1) := 'MVSU Banner Email Writer';
    l_modules(1) := 'mvsu.banner.student_email';

    ords.create_role(p_role_name => 'MVSU Banner Email Writer');
    ords.define_privilege(
        p_privilege_name => 'mvsu.banner.student_email.write',
        p_roles          => l_roles,
        p_patterns       => l_patterns,
        p_modules        => l_modules,
        p_label          => 'MVSU Banner Student Email Writer',
        p_description    => 'Allows the Argos importer to preview/update student email only.'
    );
    commit;
end;
/

--------------------------------------------------------------------------------
-- 6. OAuth client registration (DBA runs separately)
--------------------------------------------------------------------------------

-- ORDS OAuth client APIs differ by ORDS version. For ORDS 25.2+, use
-- ORDS_SECURITY / ORDS_SECURITY_ADMIN rather than the deprecated OAUTH package.
-- Register a client_credentials client, create/rotate a strong secret, and grant:
--
--   Role: MVSU Banner Email Writer
--
-- ORDS 25.4-style example (review against the installed ORDS package signature):
--
-- declare
--     l_credentials ords_types.t_client_credentials;
-- begin
--     l_credentials := ords_security.register_client(
--         p_schema         => user,
--         p_name           => 'Argos AD Importer',
--         p_grant_type     => 'client_credentials',
--         p_support_email  => 'it@mvsu.edu',
--         p_description    => 'Server-to-server client for Banner student email updates.',
--         p_client_secret  => ords_types.oauth_client_secret(
--                                 p_secret => '<GENERATE-A-LONG-RANDOM-SECRET>'
--                             )
--     );
--     ords_security.grant_client_role(
--         p_client_name => 'Argos AD Importer',
--         p_role_name   => 'MVSU Banner Email Writer'
--     );
--     commit;
--     dbms_output.put_line('CLIENT_ID=' || l_credentials.client_key.client_id);
-- end;
-- /

prompt Core ORDS contract installed. API remains fail-closed until the DBA implements MVSU_BANNER_EMAIL_IMPL and enables configuration rows.
