
pipeline {
    agent any

    environment {
        PYTHON_EXE = 'C:\\Users\\DELL\\AppData\\Local\\Programs\\Python\\Python312\\python.exe'

        BACKEND_REPO = 'https://github.com/usanex4-utt/usanex_backendapps.git'
        NODE_REPO = 'https://github.com/usanex4-utt/node-chat-service.git'
        CPP_REPO = 'https://github.com/usanex4-utt/Cpp_media_worker.git'

        GITHUB_CREDENTIAL = 'github-token'
    }

    options {
        timeout(time: 45, unit: 'MINUTES')
        buildDiscarder(logRotator(numToKeepStr: '5'))
        timestamps()
        disableConcurrentBuilds()
    }

    stages {

        // ==========================================
        // 1. BACKEND CHECKOUT
        // ==========================================
        stage('1. Backend Checkout') {
            steps {
                echo 'Checking out FastAPI Backend...'
                checkout scm
            }
        }

        // ==========================================
        // 2. NODE CHECKOUT
        // ==========================================
        stage('2. Node Checkout') {
            steps {
                echo 'Checking out Node Chat Service...'

                dir('node') {
                    deleteDir()

                    checkout([
                        $class: 'GitSCM',
                        branches: [[name: '*/main']],
                        doGenerateSubmoduleConfigurations: false,
                        userRemoteConfigs: [[
                            url: "${NODE_REPO}",
                            credentialsId: "${GITHUB_CREDENTIAL}",
                            refspec: '+refs/heads/main:refs/remotes/origin/main'
                        ]]
                    ])
                }

                echo 'Node repository checkout successful!'
            }
        }

        // ==========================================
        // 3. CPP CHECKOUT
        // ==========================================
        stage('3. C++ Checkout') {
            steps {
                echo 'Checking out C++ Media Worker...'

                dir('cpp') {
                    deleteDir()

                    checkout([
                        $class: 'GitSCM',
                        branches: [[name: '*/main']],
                        doGenerateSubmoduleConfigurations: false,
                        userRemoteConfigs: [[
                            url: "${CPP_REPO}",
                            credentialsId: "${GITHUB_CREDENTIAL}",
                            refspec: '+refs/heads/main:refs/remotes/origin/main'
                        ]]
                    ])
                }

                echo 'C++ repository checkout successful!'
            }
        }

        // ==========================================
        // 4. PYTHON ENVIRONMENT
        // ==========================================
        stage('4. Python Environment') {
            steps {
                bat '''
                    @echo off

                    if not exist "%PYTHON_EXE%" (
                        echo ERROR: Python not found!
                        exit /b 1
                    )

                    "%PYTHON_EXE%" --version
                    if errorlevel 1 exit /b 1

                    if not exist .venv\\Scripts\\python.exe (
                        "%PYTHON_EXE%" -m venv .venv
                        if errorlevel 1 exit /b 1
                    )

                    .venv\\Scripts\\python.exe -m pip install --upgrade pip
                    if errorlevel 1 exit /b 1

                    echo Python environment ready!
                '''
            }
        }

        // ==========================================
        // 5. BACKEND DEPENDENCIES
        // ==========================================
        stage('5. Backend Dependencies') {
            steps {
                bat '''
                    @echo off

                    if not exist requirements.txt (
                        echo ERROR: requirements.txt missing!
                        exit /b 1
                    )

                    .venv\\Scripts\\python.exe -m pip install -r requirements.txt

                    if errorlevel 1 exit /b 1

                    echo Backend dependencies installed!
                '''
            }
        }

        // ==========================================
        // 6. BACKEND TEST
        // ==========================================
        stage('6. Backend Test') {
            steps {
                bat '''
                    @echo off

                    .venv\\Scripts\\python.exe -c "import backend.main; print('Backend import successful!')"

                    if errorlevel 1 exit /b 1

                    echo Backend test passed!
                '''
            }
        }

        // ==========================================
        // 7. NODE BUILD AND TYPECHECK
        // ==========================================
        stage('7. Node Build and Typecheck') {
            steps {
                dir('node') {
                    bat '''
                        @echo off

                        where node
                        if errorlevel 1 exit /b 1

                        where npm
                        if errorlevel 1 exit /b 1

                        node --version
                        npm --version

                        if not exist package.json (
                            echo ERROR: package.json missing!
                            exit /b 1
                        )

                        if not exist package-lock.json (
                            echo ERROR: package-lock.json missing!
                            exit /b 1
                        )

                        call npm ci
                        if errorlevel 1 exit /b 1

                        call npm run build
                        if errorlevel 1 exit /b 1

                        call npm run typecheck --if-present
                        if errorlevel 1 exit /b 1

                        echo Node build and typecheck passed!
                    '''
                }
            }
        }

        // ==========================================
        // 8. CPP BUILD
        // ==========================================
        stage('8. C++ Build') {
            steps {
                dir('cpp') {
                    bat '''
                        @echo off

                        where docker
                        if errorlevel 1 (
                            echo ERROR: Docker is not installed!
                            exit /b 1
                        )

                        if not exist CMakeLists.txt (
                            echo ERROR: CMakeLists.txt missing!
                            exit /b 1
                        )

                        docker info
                        if errorlevel 1 (
                            echo ERROR: Docker daemon is not running!
                            exit /b 1
                        )

                        docker run --rm ^
                            -v "%CD%:/workspace" ^
                            -w /workspace ^
                            ubuntu:24.04 ^
                            bash -lc "apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y build-essential cmake pkg-config libhiredis-dev libcurl4-openssl-dev libssl-dev nlohmann-json3-dev && cmake -S . -B build -DCMAKE_BUILD_TYPE=Release && cmake --build build --parallel 2"

                        if errorlevel 1 (
                            echo ERROR: C++ build failed!
                            exit /b 1
                        )

                        echo C++ build passed!
                    '''
                }
            }
        }

        // ==========================================
        // 9. DEPLOY BACKEND
        // ==========================================
        stage('9. Deploy Backend') {
            steps {
                echo 'Deploying FastAPI Backend...'

                withCredentials([
                    string(
                        credentialsId: 'render-deploy-hook',
                        variable: 'HOOK'
                    )
                ]) {
                    bat '''
                        @echo off

                        curl.exe --fail --silent --show-error ^
                            --request POST "%HOOK%"

                        if errorlevel 1 exit /b 1

                        echo Backend deployment triggered!
                    '''
                }
            }
        }

        // ==========================================
        // 10. DEPLOY NODE
        // ==========================================
        stage('10. Deploy Node Chat') {
            steps {
                echo 'Deploying Node Chat Service...'

                withCredentials([
                    string(
                        credentialsId: 'render-node-hook',
                        variable: 'HOOK'
                    )
                ]) {
                    bat '''
                        @echo off

                        curl.exe --fail --silent --show-error ^
                            --request POST "%HOOK%"

                        if errorlevel 1 exit /b 1

                        echo Node deployment triggered!
                    '''
                }
            }
        }

        // ==========================================
        // 11. DEPLOY CPP
        // ==========================================
        stage('11. Deploy C++ Worker') {
            steps {
                echo 'Deploying C++ Media Worker...'

                withCredentials([
                    string(
                        credentialsId: 'render-cpp-hook',
                        variable: 'HOOK'
                    )
                ]) {
                    bat '''
                        @echo off

                        curl.exe --fail --silent --show-error ^
                            --request POST "%HOOK%"

                        if errorlevel 1 exit /b 1

                        echo C++ deployment triggered!
                    '''
                }
            }
        }
    }

    // ==========================================
    // POST BUILD
    // ==========================================
    post {
        success {
            echo '''
            ==========================================
                 USANEX CI/CD PIPELINE SUCCESS
            ==========================================

            BACKEND:
            Checkout + Python + Dependencies + Test

            NODE:
            Checkout + npm ci + Build + Typecheck

            C++:
            Checkout + CMake + Build

            RENDER:
            Backend deployment triggered
            Node deployment triggered
            C++ deployment triggered

            ==========================================
            '''
        }

        failure {
            echo '''
            ==========================================
                 USANEX CI/CD PIPELINE FAILED
            ==========================================

            Check the failed stage in Console Output.

            Render deployment stages will not run
            if an earlier stage fails.

            ==========================================
            '''
        }

        always {
            echo 'UtaNexa CI/CD execution completed.'
        }
    }
}
