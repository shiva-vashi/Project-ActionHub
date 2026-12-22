-- Runs that share a lock key never run at once: a queued one isn't started while another is running. '': no lock.
ALTER TABLE task_runs ADD COLUMN lock_key TEXT NOT NULL DEFAULT '';
