-- Apply once to an existing MySQL installation before deploying the account API.
-- Existing vote rows are kept as anonymous legacy totals; the raw IPs attached
-- to those rows are removed. New votes identify a user account instead.

CREATE TABLE users (
    id INT NOT NULL AUTO_INCREMENT,
    email VARCHAR(320) NOT NULL,
    password_hash VARCHAR(512) NULL,
    email_verified BOOLEAN NOT NULL DEFAULT FALSE,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    session_version INT NOT NULL DEFAULT 0,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_users_email (email)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE oauth_identities (
    id INT NOT NULL AUTO_INCREMENT,
    user_id INT NOT NULL,
    provider VARCHAR(20) NOT NULL,
    subject VARCHAR(255) NOT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_oauth_provider_subject (provider, subject),
    UNIQUE KEY uq_oauth_user_provider (user_id, provider),
    CONSTRAINT fk_oauth_identities_user
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE auth_tokens (
    id INT NOT NULL AUTO_INCREMENT,
    user_id INT NOT NULL,
    token_hash VARCHAR(64) NOT NULL,
    purpose VARCHAR(32) NOT NULL,
    new_email VARCHAR(320) NULL,
    expires_at DATETIME NOT NULL,
    consumed_at DATETIME NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_auth_tokens_hash (token_hash),
    CONSTRAINT fk_auth_tokens_user
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE login_events (
    id INT NOT NULL AUTO_INCREMENT,
    user_id INT NULL,
    email_fingerprint VARCHAR(64) NOT NULL,
    ip_address VARCHAR(45) NOT NULL,
    event_type VARCHAR(32) NOT NULL DEFAULT 'login',
    successful BOOLEAN NOT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    KEY ix_login_events_ip_time (ip_address, created_at),
    KEY ix_login_events_user_time (user_id, created_at),
    CONSTRAINT fk_login_events_user
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

ALTER TABLE phrase_votes
    MODIFY ip_address VARCHAR(45) NULL,
    DROP INDEX uq_phrase_vote_ip,
    ADD COLUMN user_id INT NULL,
    ADD UNIQUE KEY uq_phrase_vote_user (phrase_id, user_id),
    ADD CONSTRAINT fk_phrase_votes_user
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL;
UPDATE phrase_votes SET ip_address = NULL;
ALTER TABLE phrase_votes DROP COLUMN ip_address;

ALTER TABLE video_votes
    MODIFY ip_address VARCHAR(45) NULL,
    DROP INDEX uq_video_vote_ip,
    ADD COLUMN user_id INT NULL,
    ADD UNIQUE KEY uq_video_vote_user (video_id, user_id),
    ADD CONSTRAINT fk_video_votes_user
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL;
UPDATE video_votes SET ip_address = NULL;
ALTER TABLE video_votes DROP COLUMN ip_address;

ALTER TABLE comment_votes
    MODIFY ip_address VARCHAR(45) NULL,
    DROP INDEX uq_comment_vote_ip,
    ADD COLUMN user_id INT NULL,
    ADD UNIQUE KEY uq_comment_vote_user (comment_id, user_id),
    ADD CONSTRAINT fk_comment_votes_user
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL;
UPDATE comment_votes SET ip_address = NULL;
ALTER TABLE comment_votes DROP COLUMN ip_address;
