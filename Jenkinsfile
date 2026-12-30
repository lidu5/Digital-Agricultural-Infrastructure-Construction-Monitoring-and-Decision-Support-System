/*
 * DIPCMT-DSS deploy pipeline
 *
 * Flow: Jenkins (10.10.20.126) SSHes into the app server (10.10.20.141),
 * pulls the latest code, rebuilds the images and restarts the stack.
 * Migrations + collectstatic run automatically inside the backend
 * container via docker-entrypoint.sh.
 *
 * Prerequisites:
 *   - "SSH Agent" plugin installed on Jenkins
 *   - Jenkins credential <DEPLOY_SSH_CREDENTIALS_ID>: "SSH Username with
 *     private key" whose public key is in ~deploy/.ssh/authorized_keys
 *     on 10.10.20.141, and that user is in the `docker` group
 *   - Repo cloned at APP_DIR on the server, with ./.env and
 *     ./backend/.env present (they are gitignored — never commit them)
 */
pipeline {
     agent {
        label 'builtin-linux'
    }


    environment {
        DEPLOY_HOST = '10.10.20.141'
        DEPLOY_USER = 'deploy'
        APP_DIR     = '/opt/dipcmt-dss'
        SSH_CRED    = 'dipcmt-deploy-ssh'   // credential ID in Jenkins
    }

    stages {
        stage('Checkout') {
            steps { checkout scm }
        }

        stage('Backend tests') {
            steps {
                sshagent(credentials: [env.SSH_CRED]) {
                    sh """
                        ssh -o StrictHostKeyChecking=accept-new ${DEPLOY_USER}@${DEPLOY_HOST} '
                            set -e
                            cd ${APP_DIR}
                            git fetch --all
                            git checkout ${env.BRANCH_NAME ?: 'main'}
                            git pull
                            docker compose build backend
                            docker compose run --rm backend python manage.py test
                        '
                    """
                }
            }
        }

        stage('Deploy') {
            steps {
                sshagent(credentials: [env.SSH_CRED]) {
                    sh """
                        ssh -o StrictHostKeyChecking=accept-new ${DEPLOY_USER}@${DEPLOY_HOST} '
                            set -e
                            cd ${APP_DIR}
                            docker compose build
                            docker compose up -d
                            docker image prune -f
                        '
                    """
                }
            }
        }
    }

    post {
        success { echo "Deployed to http://${env.DEPLOY_HOST}" }
        failure { echo 'Deployment failed — check the console log; the previous stack is still running.' }
    }
}
