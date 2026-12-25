-- Issue #61: students_api holds UPDATE (created_at) on students.modules only so that
-- module(lock=True) can take SELECT ... FOR UPDATE (the module lock). A row lock fires no
-- trigger. Any UPDATE that changes created_at is rejected, whichever role runs it.
-- Published Students migrations 001-005 are unchanged.
CREATE FUNCTION students.reject_module_created_at_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.created_at IS DISTINCT FROM OLD.created_at THEN
        RAISE EXCEPTION 'Module creation time is immutable' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER module_created_at_immutable BEFORE UPDATE ON students.modules
    FOR EACH ROW EXECUTE FUNCTION students.reject_module_created_at_change();
