-- States live at most 15 minutes; dropping them only fails connection flows still in progress.
DROP TABLE authorization_states;
