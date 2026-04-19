  CREATE INDEX CONCURRENTLY data_policy_ca__cutoff_desc__idx
  ON commons.data_policy_ca
  ((
    COALESCE(
      as_of_date,
      effective_from,
      CASE
        WHEN publish_date IS NULL THEN NULL
        ELSE make_date(
          (publish_date / 10000)::integer,
          ((publish_date / 100) % 100)::integer,
          (publish_date % 100)::integer
        )
      END,
      authored_at
    )
  ) DESC);
