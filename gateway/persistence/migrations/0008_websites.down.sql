-- Refused while website records exist: dropping them would lose inspection evidence. The lock makes the check
-- see every committed row and blocks new registrations until the drop.
LOCK TABLE websites, website_inspections IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM websites) THEN
    RAISE EXCEPTION 'refusing to roll back: website records exist';
  END IF;
END $$;

DROP TABLE website_inspections, websites;
DROP FUNCTION afi_guard_website_inspection();
DROP FUNCTION afi_guard_website();
